"""Add optional inventory label link to business_expenses.

Revision ID: c7a9d3e14b08
Revises: 5d83c1a9f4e2
"""
from __future__ import annotations

from contextlib import nullcontext

import sqlalchemy as sa
from alembic import op

revision = "c7a9d3e14b08"
down_revision = "5d83c1a9f4e2"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_business_expenses_owner_label"


def upgrade() -> None:
    bind = op.get_bind()
    postgres = bind.dialect.name == "postgresql"
    columns = {col["name"] for col in sa.inspect(bind).get_columns("business_expenses")}
    if "label" not in columns:
        op.add_column("business_expenses", sa.Column("label", sa.String(length=100), nullable=True))

    if not postgres and INDEX_NAME in {
        idx["name"] for idx in sa.inspect(bind).get_indexes("business_expenses")
    }:
        return

    with op.get_context().autocommit_block() if postgres else nullcontext():
        if postgres:
            valid = op.get_bind().execute(
                sa.text("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"),
                {"name": INDEX_NAME},
            ).scalar_one_or_none()
            if valid is True:
                return
            if valid is False:
                op.drop_index(INDEX_NAME, table_name="business_expenses", postgresql_concurrently=True)
        op.create_index(
            INDEX_NAME,
            "business_expenses",
            ["user_id", "label"],
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    postgres = op.get_bind().dialect.name == "postgresql"
    with op.get_context().autocommit_block() if postgres else nullcontext():
        op.drop_index(
            INDEX_NAME,
            table_name="business_expenses",
            if_exists=postgres,
            postgresql_concurrently=True,
        )
    op.drop_column("business_expenses", "label")
