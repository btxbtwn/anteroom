"""listed quantity on marketplace listings

Revision ID: a1c9e7b3d5f2
Revises: a9c4e7f1b2d6
Create Date: 2026-12-15 23:30:00.000000

Live records are backfilled with the quantity their last List or Update sent:
the revision they were written from, read the way ``quantity_for`` read it (the
item's quantity, or that marketplace's own quantity rules). Joins the two
existing heads so the migration graph has one head again.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from alembic import op
import sqlalchemy as sa


revision = "a1c9e7b3d5f2"
down_revision = "a9c4e7f1b2d6"
branch_labels = None
depends_on = None

_LIVE_STATES = ("published", "pending_review")

listings_table = sa.table(
    "marketplace_listings",
    sa.column("id", sa.String),
    sa.column("marketplace", sa.String),
    sa.column("state", sa.String),
    sa.column("revision_id", sa.String),
    sa.column("listed_quantity", sa.Integer),
)
revisions_table = sa.table(
    "listing_revisions",
    sa.column("id", sa.String),
    sa.column("listing_json", sa.JSON),
)


def _quantity(value: Any) -> int | None:
    if value is None or isinstance(value, (bool, dict, list)):
        return None
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount <= 0 or amount != amount.to_integral_value():
        return None
    return int(amount)


def _sent_quantity(listing: Any, marketplace: str) -> int | None:
    if not isinstance(listing, dict):
        return None
    general = _quantity(listing.get("quantity", 1))
    if marketplace == "mercari":
        return 1
    if marketplace == "ebay":
        details = listing.get("ebay_specifics")
        variations = details.get("variations") if isinstance(details, dict) else None
        rows = variations.get("rows") if isinstance(variations, dict) else None
        if isinstance(rows, list) and rows:
            total = sum((_quantity(row.get("quantity")) or 0) for row in rows if isinstance(row, dict))
            return total or general
        return general
    if marketplace == "poshmark":
        specifics = listing.get("poshmark_specifics")
        specifics = specifics if isinstance(specifics, dict) else {}
        flag = specifics.get("multiItem")
        if flag is False or flag == "false":
            return 1
        rows = specifics.get("inventoryRows")
        if isinstance(rows, list) and rows:
            total = sum((_quantity(row.get("quantity")) or 0) for row in rows if isinstance(row, dict))
            if total:
                return total
        return general
    return general


def upgrade() -> None:
    connection = op.get_bind()
    # Adopting a database from before migrations creates the column with its tables.
    if "listed_quantity" in {column["name"] for column in sa.inspect(connection).get_columns("marketplace_listings")}:
        return
    with op.batch_alter_table("marketplace_listings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("listed_quantity", sa.Integer(), nullable=True))

    rows = connection.execute(
        sa.select(listings_table.c.id, listings_table.c.marketplace, revisions_table.c.listing_json)
        .join(revisions_table, revisions_table.c.id == listings_table.c.revision_id)
        .where(listings_table.c.state.in_(_LIVE_STATES))
    ).all()
    for row_id, marketplace, listing in rows:
        quantity = _sent_quantity(listing, marketplace)
        if quantity is not None:
            connection.execute(
                sa.update(listings_table).where(listings_table.c.id == row_id).values(listed_quantity=quantity)
            )


def downgrade() -> None:
    with op.batch_alter_table("marketplace_listings", schema=None) as batch_op:
        batch_op.drop_column("listed_quantity")
