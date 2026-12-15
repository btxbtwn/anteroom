"""Weekly business review day preference.

Revision ID: c9f1d2e3a4b5
Revises: a2f6c9d4e812
Create Date: 2026-12-15 04:10:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "c9f1d2e3a4b5"
down_revision = "a2f6c9d4e812"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("seller_email_preferences")}
    if "weekly_review_day" not in columns:
        op.add_column(
            "seller_email_preferences",
            sa.Column("weekly_review_day", sa.Integer(), nullable=False, server_default="0"),
        )


def downgrade() -> None:
    with op.batch_alter_table("seller_email_preferences") as batch:
        batch.drop_column("weekly_review_day")
