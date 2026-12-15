"""Store Etsy eligibility on listing revisions for fast hosted inventory reads.

Revision ID: c7e4a9b2f105
Revises: a2f6c9d4e812
"""
from __future__ import annotations

import json

from alembic import op
import sqlalchemy as sa


revision = "c7e4a9b2f105"
down_revision = "c9f1d2e3a4b5"
branch_labels = None
depends_on = None


def _as_dict(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None


def upgrade() -> None:
    connection = op.get_bind()
    if "etsy_eligible" not in {column["name"] for column in sa.inspect(connection).get_columns("listing_revisions")}:
        if connection.dialect.name == "postgresql":
            op.execute("SET LOCAL lock_timeout = '5s'")
        op.add_column("listing_revisions", sa.Column("etsy_eligible", sa.Boolean(), nullable=True))

    # Backfill current revisions once during migration so hosted /api/conversations
    # never decompresses listing_json on inventory reads (#2659).
    from anteroom.services.etsy_fields import etsy_eligible

    revisions = sa.table(
        "listing_revisions",
        sa.column("id", sa.String),
        sa.column("listing_json", sa.JSON),
        sa.column("etsy_eligible", sa.Boolean),
    )
    listings = sa.table("listings", sa.column("current_revision_id", sa.String))
    last_id = ""
    while True:
        batch = connection.execute(
            sa.select(
                revisions.c.id,
                revisions.c.listing_json["etsy_specifics"],
                revisions.c.listing_json["ebay_specifics"],
            )
            .join(listings, listings.c.current_revision_id == revisions.c.id)
            .where(revisions.c.etsy_eligible.is_(None), revisions.c.id > last_id)
            .order_by(revisions.c.id)
            .limit(500)
        ).all()
        if not batch:
            break
        updates = [
            {
                "revision_id": rev_id,
                "eligible": etsy_eligible({
                    "etsy_specifics": _as_dict(etsy_spec) or {},
                    "ebay_specifics": _as_dict(ebay_spec),
                }),
            }
            for rev_id, etsy_spec, ebay_spec in batch
        ]
        connection.execute(
            sa.update(revisions)
            .where(revisions.c.id == sa.bindparam("revision_id"))
            .values(etsy_eligible=sa.bindparam("eligible")),
            updates,
        )
        last_id = batch[-1][0]


def downgrade() -> None:
    op.drop_column("listing_revisions", "etsy_eligible")
