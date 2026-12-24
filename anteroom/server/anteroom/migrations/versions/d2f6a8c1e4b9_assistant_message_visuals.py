"""structured visual display blocks on assistant messages

Revision ID: d2f6a8c1e4b9
Revises: c9a4f2d7e1b6
Create Date: 2026-12-24 03:35:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = 'd2f6a8c1e4b9'
down_revision = 'c9a4f2d7e1b6'
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("assistant_messages")}
    if "visuals" not in columns:
        with op.batch_alter_table("assistant_messages") as batch:
            batch.add_column(sa.Column("visuals", sa.JSON(), nullable=True))


def downgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("assistant_messages")}
    if "visuals" in columns:
        with op.batch_alter_table("assistant_messages") as batch:
            batch.drop_column("visuals")
