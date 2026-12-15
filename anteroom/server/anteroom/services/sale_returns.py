"""Seller-recorded returns: refunds, restocking, and return shipping."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from anteroom.models.business_expense import BusinessExpense
from anteroom.models.conversation import Conversation, utcnow
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale
from anteroom.models.sale_return import SaleReturn
from anteroom.services import sales_ledger, stock_locations
from anteroom.services.api_job_lock import start_gate

ReturnReason = Literal[
    "size",
    "fit",
    "damaged",
    "not_as_described",
    "changed_mind",
    "other",
]
RETURN_REASONS: tuple[str, ...] = (
    "size",
    "fit",
    "damaged",
    "not_as_described",
    "changed_mind",
    "other",
)
REASON_LABELS = {
    "size": "Size",
    "fit": "Fit",
    "damaged": "Damaged",
    "not_as_described": "Not as described",
    "changed_mind": "Changed mind",
    "other": "Other",
}


class ReturnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: ReturnReason
    note: str = Field(default="", max_length=2000)
    returned_condition: str | None = Field(default=None, max_length=128)
    restock: bool = True
    restock_location_id: str | None = None
    refund_cents: int | None = Field(default=None, ge=0, le=999_999_999_999)
    return_shipping_cents: int = Field(default=0, ge=0, le=999_999_999_999)
    expected_revision: int = Field(ge=0)


def _money_cents(raw: object) -> int:
    if raw is None:
        return 0
    try:
        amount = Decimal(str(raw).strip().replace("$", "").replace(",", ""))
    except InvalidOperation:
        return 0
    if not amount.is_finite():
        return 0
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _cents_text(cents: int) -> str:
    return f"{Decimal(cents) / 100:.2f}"


def _iso(value: datetime | None) -> str | None:
    return (
        value.replace(tzinfo=UTC).isoformat() if isinstance(value, datetime) else value
    )


def return_view(row: SaleReturn) -> dict:
    return {
        "id": row.id,
        "sale_id": row.sale_id,
        "conversation_id": row.conversation_id,
        "reason": row.reason,
        "label": REASON_LABELS.get(row.reason, row.reason),
        "note": row.note,
        "returned_condition": row.returned_condition,
        "refund_cents": row.refund_cents,
        "return_shipping_cents": row.return_shipping_cents,
        "restock_location_id": row.restock_location_id,
        "return_expense_id": row.return_expense_id,
        "restocked_at": _iso(row.restocked_at),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def get_return(db: Session, sale_id: str) -> SaleReturn | None:
    return db.query(SaleReturn).filter(SaleReturn.sale_id == sale_id).one_or_none()


def returns_by_sale(db: Session, sale_ids: list[str]) -> dict[str, dict]:
    if not sale_ids:
        return {}
    rows = db.query(SaleReturn).filter(SaleReturn.sale_id.in_(sale_ids)).all()
    return {row.sale_id: return_view(row) for row in rows}


def _sync_shipping_expense(
    db: Session,
    sale: MarketplaceSale,
    conv: Conversation | None,
    row: SaleReturn,
    amount_cents: int,
    currency: str,
) -> str | None:
    existing = (
        db.get(BusinessExpense, row.return_expense_id)
        if row.return_expense_id
        else None
    )
    if amount_cents > 0:
        today = datetime.now(UTC).date()
        title = (conv.title if conv is not None else "") or sale.order_id
        description = f"Return shipping: {title}"[:512]
        notes = f"Return shipping for sale {sale.id}"[:4096]
        if existing is None:
            existing = BusinessExpense(
                incurred_date=today,
                amount_cents=amount_cents,
                currency=currency,
                category="shipping_labels",
                vendor="Return shipping",
                description=description,
                notes=notes,
                accounting_type="operating_expense",
                import_source="manual",
            )
            db.add(existing)
        else:
            existing.amount_cents = amount_cents
            existing.currency = currency
            existing.category = "shipping_labels"
            existing.vendor = "Return shipping"
            existing.description = description
            existing.notes = notes
            existing.accounting_type = "operating_expense"
        db.flush()
        return existing.id
    if existing is not None:
        db.delete(existing)
        db.flush()
    return None


def record_return(db: Session, sale_id: str, body: ReturnInput) -> dict:
    """Record a return against one sale, restock or retire the item, and link return shipping."""
    from anteroom.services.item_status import status_for
    from anteroom.services.vendoo_import import merge_notes, parse_notes

    with start_gate():
        sale = (
            db.query(MarketplaceSale)
            .filter(MarketplaceSale.id == sale_id)
            .with_for_update()
            .populate_existing()
            .one_or_none()
        )
        if sale is None:
            raise sales_ledger.LedgerError("Sale record not found.", 404)
        if body.expected_revision != sale.financial_revision:
            raise sales_ledger.LedgerError(
                "This sale changed. Reload it before recording the return.", 409
            )
        conv = (
            db.get(Conversation, sale.conversation_id) if sale.conversation_id else None
        )
        if body.restock and conv is None:
            raise sales_ledger.LedgerError(
                "Link this sale to an item before restocking it.", 422
            )
        if body.restock_location_id:
            if stock_locations.get_location(db, body.restock_location_id) is None:
                raise sales_ledger.LedgerError(
                    "Choose one of your stock locations.", 422
                )
        raw = dict(sale.financials) if isinstance(sale.financials, dict) else {}
        raw_currency = raw.get("currency")
        currency: str = (
            raw_currency if isinstance(raw_currency, str) and raw_currency else "USD"
        )
        existing_refunds = _money_cents(raw.get("refunds"))
        if body.refund_cents is None:
            refund_cents = existing_refunds
        else:
            refund_cents = body.refund_cents
        if sale.order_status in PAID_STATUSES and refund_cents <= 0:
            raise sales_ledger.LedgerError(
                "Enter a refund amount greater than zero, or record the refund on the marketplace first.",
                422,
            )

        row = get_return(db, sale_id)
        sale_changed = False
        if body.refund_cents is not None and refund_cents != existing_refunds:
            seller_entered = sale.source == "seller" or raw.get("source") == "seller"
            if not seller_entered and sale.order_status not in PAID_STATUSES:
                raise sales_ledger.LedgerError(
                    "The marketplace already recorded a different refund. Edit the sale amounts or record it there first.",
                    422,
                )
            raw["currency"] = currency
            raw["refunds"] = _cents_text(refund_cents)
            raw["source"] = "seller"
            raw["updated_at"] = datetime.now(UTC).isoformat()
            sale_changed = True
        if sale.order_status in PAID_STATUSES and refund_cents > 0:
            sale.order_status = "refunded"
            sale_changed = True
        if sale_changed:
            raw["order_basis"] = sales_ledger.order_basis(sale)
            sale.financials = raw
        # Every return create/edit advances the sale revision so a stale return
        # form cannot silently overwrite another tab's return fields.
        sale.financial_revision = sale.financial_revision + 1

        if row is None:
            row = SaleReturn(sale_id=sale.id, conversation_id=sale.conversation_id)
            db.add(row)
        row.conversation_id = sale.conversation_id
        row.reason = body.reason
        row.note = body.note.strip()
        row.returned_condition = (body.returned_condition or "").strip() or None
        row.refund_cents = refund_cents
        row.return_shipping_cents = body.return_shipping_cents
        row.restock_location_id = body.restock_location_id or None
        row.return_expense_id = _sync_shipping_expense(
            db,
            sale,
            conv,
            row,
            body.return_shipping_cents,
            currency,
        )
        db.flush()

        if body.restock:
            row.restocked_at = utcnow()
            if conv is not None:
                if body.restock_location_id:
                    conv.stock_location_id = body.restock_location_id
                sales_ledger.clear_returned_sold_mark(
                    db, conv, sale.marketplace, sale.id, sale.received_at
                )
                notes = parse_notes(conv.notes)
                if notes.get("vendooStatus") == "sold":
                    conv.notes = merge_notes(conv.notes, {"vendooStatus": "draft"})
                    notes = parse_notes(conv.notes)
                status = status_for(db, conv.id, notes).status
                conv.status = status
                if status != "sold":
                    conv.settled_at = None
                    conv.settled_by_seller = False
                    conv.unsettled_at = utcnow()
        else:
            row.restocked_at = None
            if conv is not None:
                # An unsellable return stays out of active inventory.
                conv.status = "draft"
                conv.settled_at = conv.settled_at or utcnow()
                conv.settled_by_seller = True
        db.commit()
        result = return_view(row)
        db.expire_all()
    return {"return": result, "sale": sales_ledger.get_sale(db, sale_id)}


def reconcile_refunded_items(db: Session, conversation_ids: set[str]) -> None:
    """Reopen automatically settled items whose last paid sale was refunded/cancelled."""
    from anteroom.repositories.queries import LISTING_STATUSES
    from anteroom.services.item_status import status_for
    from anteroom.services.vendoo_import import merge_notes, parse_notes

    if not conversation_ids:
        return
    db.flush()
    for conv_id in sorted(conversation_ids):
        conv = (
            db.query(Conversation)
            .filter(
                Conversation.id == conv_id,
                Conversation.settled_at.isnot(None),
                Conversation.settled_by_seller.is_(False),
            )
            .with_for_update()
            .populate_existing()
            .one_or_none()
        )
        if conv is None:
            continue
        for sale in (
            db.query(MarketplaceSale)
            .filter(
                MarketplaceSale.conversation_id == conv.id,
                MarketplaceSale.order_status.in_(("refunded", "cancelled")),
            )
            .all()
        ):
            sales_ledger.clear_returned_sold_mark(
                db, conv, sale.marketplace, sale.id, sale.received_at
            )
        notes = parse_notes(conv.notes)
        if notes.get("vendooStatus") == "sold":
            conv.notes = merge_notes(conv.notes, {"vendooStatus": "draft"})
            notes = parse_notes(conv.notes)
        status = status_for(db, conv.id, notes).status
        if status != "sold" and conv.status in LISTING_STATUSES:
            conv.status = status
            conv.settled_at = None
            conv.unsettled_at = utcnow()


def summary(db: Session, sale_ids: list[str]) -> dict:
    """Return counts and reasons for the filtered sales rows, with no buyer detail."""
    if not sale_ids:
        rows = []
    else:
        rows = (
            db.query(
                SaleReturn.reason,
                SaleReturn.restocked_at,
                SaleReturn.refund_cents,
                SaleReturn.return_shipping_cents,
            )
            .filter(SaleReturn.sale_id.in_(sale_ids))
            .all()
        )
    counts: dict[str, int] = {}
    for reason, _restocked, _refund, _shipping in rows:
        counts[reason] = counts.get(reason, 0) + 1
    return {
        "count": len(rows),
        "restocked": sum(
            1
            for _reason, restocked, _refund, _shipping in rows
            if restocked is not None
        ),
        "refund_cents": sum(
            int(refund or 0) for _reason, _restocked, refund, _shipping in rows
        ),
        "return_shipping_cents": sum(
            int(shipping or 0) for _reason, _restocked, _refund, shipping in rows
        ),
        "reasons": [
            {
                "reason": reason,
                "label": REASON_LABELS.get(reason, reason),
                "count": counts[reason],
            }
            for reason in RETURN_REASONS
            if reason in counts
        ],
    }
