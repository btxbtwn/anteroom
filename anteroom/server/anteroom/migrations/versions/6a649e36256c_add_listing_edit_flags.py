"""Add listing edit flags

Revision ID: 6a649e36256c
Revises: d9e2b7c4a1f3
Create Date: 2026-12-16 23:23:43.374155
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = '6a649e36256c'
down_revision = 'd9e2b7c4a1f3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Legacy adoption creates missing columns from the current models.
    if "edit_flag_reason" in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("conversations")}:
        return
    op.add_column("conversations", sa.Column("edit_flag_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("conversations", "edit_flag_reason")
