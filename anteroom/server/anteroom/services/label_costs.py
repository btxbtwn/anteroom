"""Dynamic rolling-average Cost of Goods (COG) for inventory labels linked to purchase expenses.

All ``inventory_purchases`` expenses attached to a label are pooled per currency
(case-insensitive label match). Every non-deleted item wearing that label
(drafts, active listings, and sold items) participates in the denominator,
weighted by total unit quantity (remaining + sold).

Residual split: any explicit manual COG override on an item or on a sales-ledger
line keeps its override and is deducted from that label's expense pool before
dividing the remaining pool (clamped at $0.00) across the non-overridden units.
Precedence across Anteroom is: manual item COG -> label expense pool.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.business_expense import BusinessExpense
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.repositories.note_fields import note_fields
from anteroom.services.business_expenses import round_cents
from anteroom.services.item_status import counted_sales, group_paid_lines, read_paid_lines, statuses
from anteroom.services.sales_ledger import financial_values
from anteroom.services.vendoo_import import parse_notes, split_vendoo_labels

_BUSY_STATUSES = {"in_progress", "listing", "failed"}
_BATCH_SIZE = 500


@dataclass(frozen=True)
class LabelExpenseRow:
    """One inventory-purchase expense attached to an inventory label."""

    amount_cents: int
    currency: str
    label: str


@dataclass(frozen=True)
class SaleCostOverride:
    """An explicit manual COG override recorded on a single paid sales-ledger line."""

    currency: str
    units: int
    total_cost_cents: int


@dataclass(frozen=True)
class LabelItemInput:
    """One non-deleted item reduced to the fields needed for label-pool COG."""

    conversation_id: str
    labels: tuple[str, ...]
    total_units: int
    sold_units: int
    manual_unit_cost_cents: int | None
    sale_overrides: tuple[SaleCostOverride, ...] = ()
    sold_net_by_currency: dict[str, int] = field(default_factory=dict)
    count_as_item: bool = True


class LabelPoolSummary(BaseModel):
    """Live cost-of-goods pool and return summary for one expense-linked label."""

    label: str
    key: str
    currency: str
    currencies: list[str]
    mixed_currencies: bool
    expense_count: int
    total_spent_cents: int
    spent: float
    item_count: int
    total_units: int
    sold_units: int
    pooled_units: int
    overridden_units: int
    overridden_cost_cents: int
    remaining_pool_cents: int
    cost_per_unit: float | None
    pool_exceeded: bool
    multi_label_item_count: int
    returned: float
    profit: float
    roi: float | None
    warnings: list[str]


class LabelCostsResponse(BaseModel):
    """All expense-linked label pools plus every label name available for picking."""

    pools: list[LabelPoolSummary]
    available_labels: list[str]


@dataclass(frozen=True)
class ItemLabelCostInfo:
    """Derived label-pool COG details for one listing."""

    primary_label: str
    primary_key: str
    currency: str
    cost_per_unit: float | None
    conflicting_labels: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class LabelCostSnapshot:
    """Calculated pools and per-item lookups for a seller's expense-linked labels."""

    pools: dict[str, LabelPoolSummary] = field(default_factory=dict)
    cost_by_key_currency: dict[tuple[str, str], float | None] = field(default_factory=dict)
    item_primary_key: dict[str, str] = field(default_factory=dict)
    item_conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @classmethod
    def empty(cls) -> LabelCostSnapshot:
        return cls()

    def ordered_pools(self) -> list[LabelPoolSummary]:
        return sorted(self.pools.values(), key=lambda row: (row.label.casefold(), row.label))

    def unit_cost_for_item(self, conversation_id: str, currency: str = "USD") -> float | None:
        key = self.item_primary_key.get(conversation_id)
        if key is None:
            return None
        return self.cost_by_key_currency.get((key, currency))

    def item_info(self, conversation_id: str) -> ItemLabelCostInfo | None:
        key = self.item_primary_key.get(conversation_id)
        if key is None:
            return None
        pool = self.pools.get(key)
        if pool is None:
            return None
        conflicts = self.item_conflicts.get(conversation_id, ())
        warnings: list[str] = []
        if len(conflicts) > 1:
            joined = ", ".join(conflicts)
            warnings.append(
                f"Multiple expense-linked labels ({joined}). Using {pool.label} for cost of goods."
            )
        if pool.mixed_currencies:
            warnings.append(
                f"Mixed currencies ({', '.join(pool.currencies)}) on {pool.label}; "
                f"only {pool.currency} expenses are included."
            )
        if pool.pool_exceeded:
            warnings.append(
                f"Manual cost overrides exceed the {pool.label} expense pool; "
                "remaining items are set to $0.00."
            )
        return ItemLabelCostInfo(
            primary_label=pool.label,
            primary_key=pool.key,
            currency=pool.currency,
            cost_per_unit=pool.cost_per_unit,
            conflicting_labels=conflicts,
            warnings=tuple(warnings),
        )


def _parse_decimal(value: Any) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not parsed.is_finite() or parsed < 0:
        return None
    return parsed


def _dollars_to_cents(value: Any) -> int | None:
    parsed = _parse_decimal(value)
    if parsed is None:
        return None
    return round_cents(parsed * 100)


def _cents_to_dollars(cents: int) -> float:
    return float((Decimal(cents) / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _format_money(cents: int, currency: str) -> str:
    amount = (Decimal(cents) / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if currency == "USD":
        return f"${amount:,.2f}"
    return f"{currency} {amount:,.2f}"


def read_label_expenses(db: Session) -> list[LabelExpenseRow]:
    """Load all inventory-purchase expenses that carry an inventory label."""
    query = select(
        BusinessExpense.amount_cents,
        BusinessExpense.currency,
        BusinessExpense.label,
    ).where(
        BusinessExpense.category == "inventory_purchases",
        BusinessExpense.label.is_not(None),
        BusinessExpense.accounting_type != "needs_review",
    )
    rows: list[LabelExpenseRow] = []
    for amount_cents, currency, label in db.execute(query).all():
        cleaned = " ".join(str(label or "").split())
        if cleaned:
            rows.append(LabelExpenseRow(
                amount_cents=int(amount_cents),
                currency=str(currency or "USD").upper(),
                label=cleaned,
            ))
    return rows


def build_item_inputs(
    conversations: list[tuple[str, Any, Any, dict[str, Any]]],
    facets: dict[str, tuple[Any, Any, Any, Any]],
    own: dict[str, Any],
    lines: dict[str, list[Any]],
) -> list[LabelItemInput]:
    """Extract per-item label, quantity, manual override and net-return figures from preloaded rows."""
    result: list[LabelItemInput] = []
    for conv_id, _title, status, notes in conversations:
        labels = tuple(split_vendoo_labels(notes.get("vendooLabels")))
        if not labels:
            continue
        derived = own[conv_id]
        effective = str(status) if str(status or "") in _BUSY_STATUSES else derived.status
        own_lines = lines.get(conv_id, [])
        if effective == "sold":
            own_lines = counted_sales(own_lines, derived.quantity)
        sale_lines = [] if effective in _BUSY_STATUSES else own_lines
        sold_units = sum(
            line.quantity if type(line.quantity) is int and line.quantity > 0 else 1
            for line in sale_lines
        )
        merged_away = bool(notes.get("mergedInto")) and effective != "sold"
        if merged_away:
            total_units = sold_units
            if total_units <= 0:
                continue
        else:
            total_units = max(1, derived.quantity, sold_units)

        _price, facet_cost, _brand, _category = facets.get(conv_id, (None, None, None, None))
        raw_vendoo_sale = notes.get("vendooSale")
        vendoo_sale: dict[str, Any] = raw_vendoo_sale if isinstance(raw_vendoo_sale, dict) else {}
        sale_cost = _dollars_to_cents(vendoo_sale.get("cost"))
        listing_cost = _dollars_to_cents(facet_cost)
        note_cost = _dollars_to_cents(notes.get("cog"))
        if sale_cost is not None:
            manual_unit_cost_cents = sale_cost
        elif listing_cost is not None:
            manual_unit_cost_cents = listing_cost
        else:
            manual_unit_cost_cents = note_cost

        sale_overrides: list[SaleCostOverride] = []
        sold_net_by_currency: dict[str, int] = {}
        for line in sale_lines:
            data, stale = financial_values(line)
            if not data or stale:
                continue
            cur = str(data.get("currency") or "USD").upper()
            line_units = line.quantity if type(line.quantity) is int and line.quantity > 0 else 1
            raw_item_cost = _parse_decimal(data.get("item_cost"))
            if raw_item_cost is not None:
                is_vendoo = isinstance(line.financials, dict) and line.financials.get("source") == "vendoo"
                total_cents = round_cents(raw_item_cost * (line_units if is_vendoo else 1) * 100)
                sale_overrides.append(SaleCostOverride(currency=cur, units=line_units, total_cost_cents=total_cents))
            rev = _parse_decimal(data.get("item_revenue")) or Decimal(0)
            ship_cost = _parse_decimal(data.get("shipping_cost"))
            ship_credit = _parse_decimal(data.get("shipping_credit")) or Decimal(0)
            ship_net = (ship_credit - ship_cost) if ship_cost is not None else Decimal(0)
            refunds = _parse_decimal(data.get("refunds")) or Decimal(0)
            fees = _parse_decimal(data.get("fees")) or Decimal(0)
            net_cents = round_cents((rev + ship_net - refunds - fees) * 100)
            sold_net_by_currency[cur] = sold_net_by_currency.get(cur, 0) + net_cents

        result.append(LabelItemInput(
            conversation_id=conv_id,
            labels=labels,
            total_units=total_units,
            sold_units=sold_units,
            manual_unit_cost_cents=manual_unit_cost_cents,
            sale_overrides=tuple(sale_overrides),
            sold_net_by_currency=sold_net_by_currency,
            count_as_item=not merged_away,
        ))
    return result


def compute_label_pools(
    expenses: Iterable[LabelExpenseRow],
    items: Iterable[LabelItemInput],
) -> LabelCostSnapshot:
    """Pure calculation of dynamic rolling-average label COG pools with residual split."""
    expense_count: dict[str, int] = {}
    cents_by_key_currency: dict[str, dict[str, int]] = {}
    spellings: dict[str, dict[str, int]] = {}

    for row in expenses:
        cleaned = " ".join(row.label.split())
        if not cleaned:
            continue
        key = cleaned.casefold()
        expense_count[key] = expense_count.get(key, 0) + 1
        by_cur = cents_by_key_currency.setdefault(key, {})
        cur = row.currency.upper()
        by_cur[cur] = by_cur.get(cur, 0) + row.amount_cents
        counts = spellings.setdefault(key, {})
        counts[cleaned] = counts.get(cleaned, 0) + 1

    if not cents_by_key_currency:
        return LabelCostSnapshot.empty()

    item_list = list(items)
    for item in item_list:
        for lbl in item.labels:
            cleaned = " ".join(lbl.split())
            key = cleaned.casefold()
            if key in spellings:
                spellings[key][cleaned] = spellings[key].get(cleaned, 0) + 1

    display_name = {
        key: max(counts.items(), key=lambda entry: (entry[1], entry[0]))[0]
        for key, counts in spellings.items()
    }
    primary_currency = {
        key: "USD" if "USD" in by_cur else sorted(by_cur)[0]
        for key, by_cur in cents_by_key_currency.items()
    }

    item_counts: dict[str, int] = {key: 0 for key in cents_by_key_currency}
    total_units_by_key: dict[str, int] = {key: 0 for key in cents_by_key_currency}
    sold_units_by_key: dict[str, int] = {key: 0 for key in cents_by_key_currency}
    multi_label_counts: dict[str, int] = {key: 0 for key in cents_by_key_currency}
    pooled_units_by_key_cur: dict[tuple[str, str], int] = {}
    overridden_units_by_key_cur: dict[tuple[str, str], int] = {}
    overridden_cents_by_key_cur: dict[tuple[str, str], int] = {}
    returned_cents_by_key_cur: dict[tuple[str, str], int] = {}
    item_primary_key: dict[str, str] = {}
    item_conflicts: dict[str, tuple[str, ...]] = {}

    for item in item_list:
        matched = sorted(
            {key for lbl in item.labels if (key := " ".join(lbl.split()).casefold()) in cents_by_key_currency},
            key=lambda key: (0 if "USD" in cents_by_key_currency[key] else 1, key),
        )
        if not matched:
            continue
        primary_key = matched[0]
        item_primary_key[item.conversation_id] = primary_key
        if len(matched) > 1:
            item_conflicts[item.conversation_id] = tuple(display_name[k] for k in matched)
            for key in matched:
                multi_label_counts[key] += 1

        if item.count_as_item:
            item_counts[primary_key] += 1
        total_units_by_key[primary_key] += item.total_units
        sold_units_by_key[primary_key] += item.sold_units

        currencies_for_pool = cents_by_key_currency[primary_key]
        mixed = len(currencies_for_pool) > 1
        for cur in currencies_for_pool:
            pair = (primary_key, cur)
            if cur in item.sold_net_by_currency:
                returned_cents_by_key_cur[pair] = returned_cents_by_key_cur.get(pair, 0) + item.sold_net_by_currency[cur]

            sale_overridden_units = 0
            sale_overridden_cents = 0
            for override in item.sale_overrides:
                if override.currency == cur:
                    sale_overridden_units += override.units
                    sale_overridden_cents += override.total_cost_cents

            remaining_units = max(0, item.total_units - sale_overridden_units)
            apply_item_override = item.manual_unit_cost_cents is not None and (cur == "USD" or not mixed)
            if apply_item_override and item.manual_unit_cost_cents is not None:
                overridden_units_by_key_cur[pair] = (
                    overridden_units_by_key_cur.get(pair, 0) + sale_overridden_units + remaining_units
                )
                overridden_cents_by_key_cur[pair] = (
                    overridden_cents_by_key_cur.get(pair, 0)
                    + sale_overridden_cents
                    + item.manual_unit_cost_cents * remaining_units
                )
            else:
                overridden_units_by_key_cur[pair] = overridden_units_by_key_cur.get(pair, 0) + sale_overridden_units
                overridden_cents_by_key_cur[pair] = overridden_cents_by_key_cur.get(pair, 0) + sale_overridden_cents
                pooled_units_by_key_cur[pair] = pooled_units_by_key_cur.get(pair, 0) + remaining_units

    pools: dict[str, LabelPoolSummary] = {}
    cost_by_key_currency: dict[tuple[str, str], float | None] = {}

    for key, by_cur in cents_by_key_currency.items():
        currencies = sorted(by_cur)
        mixed = len(currencies) > 1
        primary_cur = primary_currency[key]
        label_name = display_name[key]

        for cur, spent_cents in by_cur.items():
            pair = (key, cur)
            p_units = pooled_units_by_key_cur.get(pair, 0)
            o_cents = overridden_cents_by_key_cur.get(pair, 0)
            rem_cents = max(0, spent_cents - o_cents)
            if p_units > 0:
                per_unit = float(
                    (Decimal(rem_cents) / Decimal(p_units) / Decimal(100)).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP,
                    )
                )
            else:
                per_unit = None
            cost_by_key_currency[pair] = per_unit

        pair = (key, primary_cur)
        spent_cents = by_cur[primary_cur]
        o_units = overridden_units_by_key_cur.get(pair, 0)
        o_cents = overridden_cents_by_key_cur.get(pair, 0)
        p_units = pooled_units_by_key_cur.get(pair, 0)
        rem_cents = max(0, spent_cents - o_cents)
        pool_exceeded = o_cents > spent_cents
        spent_dollars = _cents_to_dollars(spent_cents)
        returned_dollars = _cents_to_dollars(returned_cents_by_key_cur.get(pair, 0))
        profit_dollars = round(returned_dollars - spent_dollars, 2)
        roi = round((returned_dollars - spent_dollars) / spent_dollars, 3) if spent_dollars > 0 else None

        warnings: list[str] = []
        if mixed:
            warnings.append(
                f"Mixed currencies ({', '.join(currencies)}) on {label_name} — "
                f"only {primary_cur} expenses are included in auto-calculated cost of goods."
            )
        if pool_exceeded:
            warnings.append(
                f"Manual cost overrides ({_format_money(o_cents, primary_cur)}) exceed the "
                f"{label_name} expense pool ({_format_money(spent_cents, primary_cur)}); "
                "remaining items are set to $0.00."
            )
        multi = multi_label_counts[key]
        if multi > 0:
            warnings.append(
                f"{multi} {'item wears' if multi == 1 else 'items wear'} multiple expense-linked labels; "
                "each item uses one label deterministically."
            )

        pools[key] = LabelPoolSummary(
            label=label_name,
            key=key,
            currency=primary_cur,
            currencies=currencies,
            mixed_currencies=mixed,
            expense_count=expense_count[key],
            total_spent_cents=spent_cents,
            spent=spent_dollars,
            item_count=item_counts[key],
            total_units=total_units_by_key[key],
            sold_units=sold_units_by_key[key],
            pooled_units=p_units,
            overridden_units=o_units,
            overridden_cost_cents=o_cents,
            remaining_pool_cents=rem_cents,
            cost_per_unit=cost_by_key_currency[pair],
            pool_exceeded=pool_exceeded,
            multi_label_item_count=multi,
            returned=returned_dollars,
            profit=profit_dollars,
            roi=roi,
            warnings=warnings,
        )

    return LabelCostSnapshot(
        pools=pools,
        cost_by_key_currency=cost_by_key_currency,
        item_primary_key=item_primary_key,
        item_conflicts=item_conflicts,
    )


def _load_labelled_conversations(
    db: Session,
    target_keys: set[str] | None,
    *,
    all_expense_keys: set[str] | None = None,
) -> tuple[
    list[tuple[str, Any, Any, dict[str, Any]]],
    dict[str, tuple[Any, Any, Any, Any]],
    dict[str, Any],
    dict[str, list[Any]],
    set[str],
]:
    """Read only conversations wearing labels in ``target_keys`` (and any transitively overlapping expense labels)."""
    conv_rows = db.query(
        Conversation.id,
        Conversation.title,
        Conversation.status,
        note_fields(Conversation.notes, db.get_bind()),
    ).filter(Conversation.notes.contains("vendooLabels")).all()

    universe = all_expense_keys if all_expense_keys is not None else target_keys
    candidates: list[tuple[str, Any, Any, dict[str, Any], set[str]]] = []
    for conv_id, title, status, notes_raw in conv_rows:
        parsed = parse_notes(notes_raw)
        labels = split_vendoo_labels(parsed.get("vendooLabels"))
        if not labels:
            continue
        item_keys = {lbl.casefold() for lbl in labels}
        if universe is not None:
            item_keys &= universe
            if not item_keys:
                continue
        candidates.append((conv_id, title, status, parsed, item_keys))

    if not candidates:
        return [], {}, {}, {}, set()

    if target_keys is not None:
        # Expand to the connected component of expense-linked labels reachable from
        # target_keys so multi-label overlaps compute identically while unrelated
        # purchase lots skip ListingRevision / MarketplaceSale / status queries.
        component: set[str] = set(target_keys)
        changed = True
        while changed:
            changed = False
            for _conv_id, _title, _status, _parsed, item_keys in candidates:
                if item_keys & component and not item_keys.issubset(component):
                    component |= item_keys
                    changed = True
        conversations = [
            (conv_id, title, status, parsed)
            for conv_id, title, status, parsed, item_keys in candidates
            if item_keys & component
        ]
    else:
        component = set(universe or ())
        conversations = [
            (conv_id, title, status, parsed)
            for conv_id, title, status, parsed, _item_keys in candidates
        ]

    if not conversations:
        return [], {}, {}, {}, component

    conv_ids = sorted({row[0] for row in conversations})
    facets: dict[str, tuple[Any, Any, Any, Any]] = {}
    fields = ListingRevision.inventory_fields
    facet_base = (
        db.query(Listing.conversation_id, fields["cost"])
        .join(
            ListingRevision,
            (ListingRevision.id == Listing.current_revision_id)
            & (ListingRevision.conversation_id == Listing.conversation_id)
            & (ListingRevision.user_id == Listing.user_id),
        )
    )
    for start in range(0, len(conv_ids), _BATCH_SIZE):
        batch = conv_ids[start:start + _BATCH_SIZE]
        for conv_id, cost in facet_base.filter(Listing.conversation_id.in_(batch)).all():
            facets[conv_id] = (None, cost, None, None)

    paid = [
        line
        for start in range(0, len(conv_ids), _BATCH_SIZE)
        for line in read_paid_lines(db, set(conv_ids[start:start + _BATCH_SIZE]))
    ]
    lines = group_paid_lines(paid)
    own = statuses(db, [(row[0], row[3]) for row in conversations], preloaded_lines=lines)
    return conversations, facets, own, lines, component


def compute_label_pools_for_keys(
    db: Session,
    target_keys: set[str],
    *,
    preloaded_expenses: list[LabelExpenseRow] | None = None,
) -> LabelCostSnapshot:
    """Compute pools for a subset of expense-linked label keys (used by scoped reads)."""
    expenses = read_label_expenses(db) if preloaded_expenses is None else preloaded_expenses
    if not expenses or not target_keys:
        return LabelCostSnapshot.empty()
    filtered_expenses = [row for row in expenses if row.label.casefold() in target_keys]
    if not filtered_expenses:
        return LabelCostSnapshot.empty()
    all_expense_keys = {row.label.casefold() for row in expenses}
    conversations, facets, own, lines, component = _load_labelled_conversations(
        db, target_keys, all_expense_keys=all_expense_keys,
    )
    component_expenses = [row for row in expenses if row.label.casefold() in component]
    return compute_label_pools(component_expenses, build_item_inputs(conversations, facets, own, lines))


def load_label_cost_snapshot(db: Session) -> LabelCostSnapshot:
    """Compute all expense-linked label pools from the database."""
    expenses = read_label_expenses(db)
    if not expenses:
        return LabelCostSnapshot.empty()
    expense_keys = {row.label.casefold() for row in expenses}
    conversations, facets, own, lines, _component = _load_labelled_conversations(
        db, None, all_expense_keys=expense_keys,
    )
    return compute_label_pools(expenses, build_item_inputs(conversations, facets, own, lines))


def label_costs_response(db: Session) -> LabelCostsResponse:
    """Payload for GET /api/business-expenses/label-costs."""
    from anteroom.services.inventory_labels import label_counts

    snapshot = load_label_cost_snapshot(db)
    seen: dict[str, str] = {}
    for row in label_counts(db):
        lbl = str(row["label"])
        seen.setdefault(lbl.casefold(), lbl)
    for pool in snapshot.ordered_pools():
        seen.setdefault(pool.key, pool.label)
    available = sorted(seen.values(), key=lambda name: (name.casefold(), name))
    return LabelCostsResponse(pools=snapshot.ordered_pools(), available_labels=available)


def item_label_costs(
    db: Session,
    conv_notes: list[tuple[str, dict[str, Any]]],
    *,
    currency: str = "USD",
) -> dict[str, float | None]:
    """Return derived label-pool COG per item for ``conv_notes`` (zero queries when no item has labels)."""
    if not conv_notes:
        return {}
    worn_keys = {
        lbl.casefold()
        for _conv_id, notes in conv_notes
        for lbl in split_vendoo_labels(notes.get("vendooLabels"))
    }
    if not worn_keys:
        return {}
    expenses = read_label_expenses(db)
    if not expenses:
        return {}
    relevant_keys = {row.label.casefold() for row in expenses if row.label.casefold() in worn_keys}
    if not relevant_keys:
        return {}
    snapshot = compute_label_pools_for_keys(db, relevant_keys, preloaded_expenses=expenses)
    return {
        conv_id: snapshot.unit_cost_for_item(conv_id, currency)
        for conv_id, _notes in conv_notes
        if conv_id in snapshot.item_primary_key
    }


def describe_item_cost(
    db: Session,
    conv: Conversation,
    listing_doc: dict[str, Any],
    notes: dict[str, Any],
) -> dict[str, Any]:
    """Describe an item's effective Cost of Goods and its source for MCP get_listing."""
    raw_vendoo_sale = notes.get("vendooSale")
    vendoo_sale: dict[str, Any] = raw_vendoo_sale if isinstance(raw_vendoo_sale, dict) else {}
    manual_cents = _dollars_to_cents(vendoo_sale.get("cost"))
    if manual_cents is None:
        manual_cents = _dollars_to_cents(listing_doc.get("cost"))
    if manual_cents is None:
        manual_cents = _dollars_to_cents(notes.get("cog"))

    labels = split_vendoo_labels(notes.get("vendooLabels"))
    label_info: ItemLabelCostInfo | None = None
    if labels:
        expenses = read_label_expenses(db)
        expense_keys = {row.label.casefold() for row in expenses}
        matched_keys = {lbl.casefold() for lbl in labels if lbl.casefold() in expense_keys}
        if matched_keys:
            snapshot = compute_label_pools_for_keys(db, matched_keys, preloaded_expenses=expenses)
            label_info = snapshot.item_info(conv.id)

    warnings = list(label_info.warnings) if label_info else []
    if manual_cents is not None:
        return {
            "amount": _cents_to_dollars(manual_cents),
            "source": "manual",
            "label": label_info.primary_label if label_info else None,
            "warnings": warnings,
        }
    if label_info is not None and label_info.cost_per_unit is not None:
        return {
            "amount": label_info.cost_per_unit,
            "source": "label",
            "label": label_info.primary_label,
            "currency": label_info.currency,
            "warnings": warnings,
        }
    return {
        "amount": None,
        "source": None,
        "label": label_info.primary_label if label_info else None,
        "warnings": warnings,
    }
