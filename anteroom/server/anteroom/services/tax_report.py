"""Tax-ready summary of recorded sales, expenses, and unsold inventory.

This is a planning summary, not tax advice. It reads only local records and
never calls a marketplace.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy.orm import Session

from anteroom.database import end_read
from anteroom.services import business_expenses, inventory_analytics, profit_and_loss, sales_ledger
from anteroom.services import sales_records as sales_records_service
from anteroom.services.ledger_exports import text as safe_text

AccountingMode = Literal["accrual", "cash"]

TAX_LINES: dict[str, dict[str, str]] = {
    "inventory_purchases": {
        "us": "Schedule C, Part I, Line 4 - Cost of goods sold",
        "ca": "T2125, Part 5, Line 8518 - Purchases",
    },
    "sourcing_transportation": {
        "us": "Schedule C, Part II, Line 27a - Other expenses (sourcing transportation)",
        "ca": "T2125, Part 4, Line 9200 - Travel",
    },
    "shipping_supplies": {
        "us": "Schedule C, Part II, Line 22 - Supplies (shipping supplies)",
        "ca": "T2125, Part 4, Line 8810 - Office expenses and supplies",
    },
    "shipping_labels": {
        "us": "Schedule C, Part II, Line 27a - Other expenses (postage and shipping)",
        "ca": "T2125, Part 4, Line 8780 - Postage and courier",
    },
    "platform_fees": {
        "us": "Schedule C, Part II, Line 10 - Commissions and fees",
        "ca": "T2125, Part 4, Line 9275 - Other expenses (platform fees)",
    },
    "software_subscriptions": {
        "us": "Schedule C, Part II, Line 18 - Office expense (software)",
        "ca": "T2125, Part 4, Line 8810 - Office expenses",
    },
    "equipment": {
        "us": "Schedule C, Part II, Line 13 - Depreciation and section 179 (or Line 27a)",
        "ca": "T2125, Part 4, Line 9936 - Capital cost allowance (or Line 8810)",
    },
    "home_office": {
        "us": "Schedule C, Part II, Line 30 - Business use of home",
        "ca": "T2125, Part 4, Line 9945 - Business-use-of-home expenses",
    },
    "advertising": {
        "us": "Schedule C, Part II, Line 8 - Advertising",
        "ca": "T2125, Part 4, Line 8521 - Advertising",
    },
    "mileage": {
        "us": "Schedule C, Part II, Line 9 - Car and truck expenses",
        "ca": "T2125, Part 4, Line 9281 - Motor vehicle expenses",
    },
    "other": {
        "us": "Schedule C, Part II, Line 27a - Other expenses",
        "ca": "T2125, Part 4, Line 9275 - Other expenses",
    },
}

CATEGORY_LABELS: dict[str, str] = {
    "inventory_purchases": "Inventory purchases",
    "sourcing_transportation": "Sourcing transportation",
    "shipping_supplies": "Shipping supplies",
    "shipping_labels": "Shipping labels",
    "platform_fees": "Platform fees",
    "software_subscriptions": "Software subscriptions",
    "equipment": "Equipment",
    "home_office": "Home office",
    "advertising": "Advertising",
    "mileage": "Mileage",
    "other": "Other",
}

CATEGORY_ORDER = tuple(TAX_LINES)
DISCLAIMER = "This summary is for planning only and is not tax advice. Confirm figures and line mappings with a tax professional."


class TaxMarketplace(BaseModel):
    marketplace: str
    lines: int
    gross_sales_cents: int
    refunds_cents: int
    fees_cents: int
    shipping_credit_cents: int
    shipping_cost_cents: int
    incomplete_sales: int
    reported_1099k_cents: int | None = None
    difference_cents: int | None = None


class TaxExpenseLine(BaseModel):
    category: str
    label: str
    amount_cents: int
    count: int
    schedule_c_us: str
    schedule_c_ca: str


class TaxCurrencyReport(BaseModel):
    currency: str
    gross_sales_cents: int
    shipping_credit_cents: int
    refunds_cents: int
    net_revenue_cents: int
    fees_cents: int
    shipping_cost_cents: int
    cogs_cents: int
    cogs_line_us: str
    cogs_line_ca: str
    operating_expenses_cents: int
    net_profit_cents: int
    incomplete_sales: int
    expenses: list[TaxExpenseLine]
    marketplaces: list[TaxMarketplace]


class TaxInventory(BaseModel):
    active_listings: int
    cost_known: int
    unsold_cost_cents: int | None = None


class TaxReport(BaseModel):
    start: str
    end: str
    mode: AccountingMode
    currencies: list[TaxCurrencyReport]
    inventory: TaxInventory
    warnings: list[str]
    disclaimer: str = DISCLAIMER


def parse_reported_1099k(raw: str | None) -> dict[str, int]:
    """Parse a JSON object of marketplace to USD dollar amount into cents."""
    if raw is None or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Enter 1099-K amounts as a JSON object of marketplace to dollar amount.") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Enter 1099-K amounts as a JSON object of marketplace to dollar amount.")
    reportable = set(sales_ledger.MARKETPLACES)
    amounts: dict[str, int] = {}
    for key, value in parsed.items():
        market = str(key).strip().lower()
        if market not in reportable:
            raise ValueError(f"1099-K amounts are only for {', '.join(sales_ledger.MARKETPLACES)}.")
        if value is None:
            continue
        raw_number = str(value).strip().replace("$", "").replace(",", "")
        if not raw_number:
            continue
        try:
            amount = Decimal(raw_number)
        except InvalidOperation as exc:
            raise ValueError(f"Enter a dollar amount for {market}'s 1099-K.") from exc
        if not amount.is_finite() or amount < 0:
            raise ValueError(f"Enter a dollar amount of zero or more for {market}'s 1099-K.")
        amounts[market] = int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return amounts


def _money_cents(financials: dict[str, Any], key: str) -> int:
    value = financials.get(key)
    if value is None:
        return 0
    return business_expenses.round_cents(Decimal(value) * 100)


def _marketplace_empty() -> dict[str, int]:
    return {
        "lines": 0,
        "gross_sales_cents": 0,
        "refunds_cents": 0,
        "fees_cents": 0,
        "shipping_credit_cents": 0,
        "shipping_cost_cents": 0,
        "incomplete_sales": 0,
    }


def report(
    db: Session,
    start: date,
    end: date,
    mode: AccountingMode = "accrual",
    *,
    reported_1099k: str | None = None,
    release: bool = False,
) -> TaxReport:
    """Build the tax summary for a date range, using the same sales window as P&L."""
    if mode not in ("accrual", "cash"):
        raise ValueError("Choose accrual or cash accounting.")
    if start > end or start < date(1970, 1, 1) or end > datetime.now(UTC).date():
        raise sales_ledger.LedgerError("Choose a valid date range from 1970 through today.")
    reported = parse_reported_1099k(reported_1099k)
    inputs, lines = sales_records_service.read_report_inputs(db)
    analytics_rows = inventory_analytics.rows_from_inputs(inputs)
    preloaded = sales_records_service.records_from_lines(
        lines, analytics_rows, financials_cache={}, include_edit_basis=False, include_totals=False,
    )
    if release:
        end_read(db)
    sales = sales_ledger.sale_records(db, start, end, preloaded_records=preloaded)
    reports = profit_and_loss.report(db, start, end, mode, sales=sales)

    fields = profit_and_loss.SALES_FIELDS if mode == "accrual" else {
        key: value for key, value in profit_and_loss.SALES_FIELDS.items() if key != "COGS"
    }
    groups: dict[str, dict[str, dict[str, int]]] = defaultdict(dict)
    for sale in sales:
        if sale["order_status"] in {"cancelled", "cancellation_pending"}:
            continue
        financials = sale["financials"]
        currency = (financials or {}).get("currency") or "Unassigned"
        market = str(sale["marketplace"])
        row = groups[currency].setdefault(market, _marketplace_empty())
        row["lines"] += 1
        stale = bool(sale["financials_stale"])
        if (
            stale
            or not financials
            or not sale["sold_at"]
            or any(financials.get(key) is None for key in fields.values() if key != "refunds")
        ):
            row["incomplete_sales"] += 1
        if stale or not financials:
            continue
        row["gross_sales_cents"] += _money_cents(financials, "item_revenue")
        row["refunds_cents"] += _money_cents(financials, "refunds")
        row["fees_cents"] += _money_cents(financials, "fees")
        row["shipping_credit_cents"] += _money_cents(financials, "shipping_credit")
        row["shipping_cost_cents"] += _money_cents(financials, "shipping_cost")

    operating: dict[str, dict[str, list[int]]] = defaultdict(dict)
    for expense in db.scalars(business_expenses.entries(start, end)):
        if expense.accounting_type in {"needs_review", "inventory_purchase"}:
            continue
        currency = expense.currency or "USD"
        bucket = operating[currency].setdefault(expense.category, [0, 0])
        bucket[0] += expense.amount_cents
        bucket[1] += 1

    sold_units: dict[str, int] = {}
    for row in analytics_rows:
        if row.status == "sold" and row.sale_id:
            sold_units[row.conversation_id] = sold_units.get(row.conversation_id, 0) + max(1, row.sale_quantity)
    active = [row for row in analytics_rows if row.status == "active" and row.stock]
    known = [row for row in active if row.has_cost]
    remaining_units = {
        row.conversation_id: max(0, row.listing_quantity - sold_units.get(row.conversation_id, 0))
        for row in known
    }
    inventory = TaxInventory(
        active_listings=len(active),
        cost_known=len(known),
        unsold_cost_cents=round(sum(remaining_units[row.conversation_id] * (row.cost or 0.0) for row in known) * 100)
        if known else None,
    )
    warnings: list[str] = []
    if inventory.active_listings > inventory.cost_known:
        missing = inventory.active_listings - inventory.cost_known
        warnings.append(
            f"{missing} of {inventory.active_listings} active listings have no recorded cost; "
            "unsold inventory cost counts only known costs."
        )

    currencies: list[TaxCurrencyReport] = []
    cogs_label = "COGS" if mode == "accrual" else "Inventory Purchases"
    for pnl in reports:
        lines = {line.label: line.amount_cents for line in pnl.lines}
        currency = pnl.currency
        if pnl.incomplete_sales:
            warnings.append(
                f"{currency}: {pnl.incomplete_sales} sales have missing or out-of-date figures; "
                "totals use recorded figures."
            )
        if currency == "Unassigned":
            warnings.append(
                "Some sales have no currency; they are grouped under Unassigned and cannot be reconciled to a 1099-K."
            )
        expenses = []
        for category in CATEGORY_ORDER:
            if category not in operating.get(currency, {}):
                continue
            amount, count = operating[currency][category]
            mapping = TAX_LINES[category]
            expenses.append(TaxExpenseLine(
                category=category,
                label=CATEGORY_LABELS[category],
                amount_cents=amount,
                count=count,
                schedule_c_us=mapping["us"],
                schedule_c_ca=mapping["ca"],
            ))
        market_groups = groups.get(currency, {})
        market_names = [
            name for name in sales_ledger.SALE_MARKETPLACES
            if name in market_groups or (currency == "USD" and name in reported)
        ]
        marketplaces = []
        for name in market_names:
            data = market_groups.get(name) or _marketplace_empty()
            reported_cents = (
                reported.get(name)
                if currency == "USD" and name in sales_ledger.MARKETPLACES
                else None
            )
            difference = reported_cents - data["gross_sales_cents"] if reported_cents is not None else None
            marketplaces.append(TaxMarketplace(
                marketplace=name,
                lines=data["lines"],
                gross_sales_cents=data["gross_sales_cents"],
                refunds_cents=data["refunds_cents"],
                fees_cents=data["fees_cents"],
                shipping_credit_cents=data["shipping_credit_cents"],
                shipping_cost_cents=data["shipping_cost_cents"],
                incomplete_sales=data["incomplete_sales"],
                reported_1099k_cents=reported_cents,
                difference_cents=difference,
            ))
        currencies.append(TaxCurrencyReport(
            currency=currency,
            gross_sales_cents=lines.get("Gross Sales", 0),
            shipping_credit_cents=lines.get("Collected Shipping", 0),
            refunds_cents=lines.get("Refunds", 0),
            net_revenue_cents=lines.get("Net Revenue", 0),
            fees_cents=lines.get("Marketplace Fees", 0),
            shipping_cost_cents=lines.get("Shipping Costs", 0),
            cogs_cents=lines.get(cogs_label, 0),
            cogs_line_us=TAX_LINES["inventory_purchases"]["us"],
            cogs_line_ca=TAX_LINES["inventory_purchases"]["ca"],
            operating_expenses_cents=lines.get("Operating Expenses", 0),
            net_profit_cents=lines.get("Net Profit", 0),
            incomplete_sales=pnl.incomplete_sales,
            expenses=expenses,
            marketplaces=marketplaces,
        ))
    if reported and not any(row.currency == "USD" for row in currencies):
        marketplaces = []
        for name in sales_ledger.SALE_MARKETPLACES:
            if name not in reported:
                continue
            marketplaces.append(TaxMarketplace(
                marketplace=name,
                lines=0,
                gross_sales_cents=0,
                refunds_cents=0,
                fees_cents=0,
                shipping_credit_cents=0,
                shipping_cost_cents=0,
                incomplete_sales=0,
                reported_1099k_cents=reported[name],
                difference_cents=reported[name],
            ))
        currencies.append(TaxCurrencyReport(
            currency="USD",
            gross_sales_cents=0,
            shipping_credit_cents=0,
            refunds_cents=0,
            net_revenue_cents=0,
            fees_cents=0,
            shipping_cost_cents=0,
            cogs_cents=0,
            cogs_line_us=TAX_LINES["inventory_purchases"]["us"],
            cogs_line_ca=TAX_LINES["inventory_purchases"]["ca"],
            operating_expenses_cents=0,
            net_profit_cents=0,
            incomplete_sales=0,
            expenses=[],
            marketplaces=marketplaces,
        ))
    return TaxReport(
        start=start.isoformat(),
        end=end.isoformat(),
        mode=mode,
        currencies=currencies,
        inventory=inventory,
        warnings=warnings,
    )


def _money_string(cents: int | None) -> str:
    if cents is None:
        return ""
    return f"{Decimal(cents) / 100:.2f}"


def tax_report_csv(report: TaxReport) -> str:
    """Flat CSV with summary, marketplace reconciliation, expense mapping and warnings."""
    from anteroom.services.expense_csv import render

    headers = (
        "start", "end", "mode", "currency", "section", "item", "tax_line_us", "tax_line_ca",
        "amount", "reported_1099k", "difference", "incomplete_sales", "warning",
    )
    rows: list[list[Any]] = []
    for currency in report.currencies:
        base = (report.start, report.end, report.mode, safe_text(currency.currency))
        cogs_label = "COGS" if report.mode == "accrual" else "Inventory purchases"
        for label, amount, us, ca in (
            ("Gross sales", currency.gross_sales_cents, "", ""),
            ("Collected shipping", currency.shipping_credit_cents, "", ""),
            ("Refunds", currency.refunds_cents, "", ""),
            ("Net revenue", currency.net_revenue_cents, "", ""),
            ("Marketplace fees", currency.fees_cents, "", ""),
            ("Shipping costs", currency.shipping_cost_cents, "", ""),
            (cogs_label, currency.cogs_cents, currency.cogs_line_us, currency.cogs_line_ca),
            ("Operating expenses", currency.operating_expenses_cents, "", ""),
            ("Net profit", currency.net_profit_cents, "", ""),
        ):
            rows.append([
                *base, "summary", safe_text(label), safe_text(us), safe_text(ca),
                _money_string(amount), "", "", currency.incomplete_sales, "",
            ])
        for market in currency.marketplaces:
            rows.append([
                *base, "marketplace", safe_text(market.marketplace), "", "",
                _money_string(market.gross_sales_cents),
                _money_string(market.reported_1099k_cents),
                _money_string(market.difference_cents),
                market.incomplete_sales, "",
            ])
        for expense in currency.expenses:
            rows.append([
                *base, "expense", safe_text(expense.label),
                safe_text(expense.schedule_c_us), safe_text(expense.schedule_c_ca),
                _money_string(expense.amount_cents), "", "", "", "",
            ])
    inventory = report.inventory
    missing_note = (
        f"{inventory.active_listings - inventory.cost_known} of {inventory.active_listings} active listings have no recorded cost."
        if inventory.active_listings > inventory.cost_known else ""
    )
    rows.append([
        report.start, report.end, report.mode, "", "inventory",
        safe_text(f"Unsold active inventory cost ({inventory.active_listings} active, {inventory.cost_known} with recorded cost)"),
        "", "", _money_string(inventory.unsold_cost_cents), "", "", "", safe_text(missing_note),
    ])
    for warning in report.warnings:
        rows.append([
            report.start, report.end, report.mode, "", "warning", safe_text(warning),
            "", "", "", "", "", "", safe_text(warning),
        ])
    return render(headers, rows)
