"""A draft's hold reason, which keeps it out of Ready to list and scheduling.

Revision ID: e7c3a1f9b2d4
Revises: a1c9e7b3d5f2
Create Date: 2026-11-30 12:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "e7c3a1f9b2d4"
down_revision = "a1c9e7b3d5f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Adopting a database from before migrations creates the column with its tables.
    if "draft_hold_reason" in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("listings")}:
        return
    with op.batch_alter_table("listings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("draft_hold_reason", sa.String(length=120), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("listings", schema=None) as batch_op:
        batch_op.drop_column("draft_hold_reason")
