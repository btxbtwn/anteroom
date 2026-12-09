"""Add shared sourcing_lots catalog table for wholesale sourcing over MCP.

Revision ID: a2f6c9d4e812
Revises: c9d4e6f2a3b5
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "a2f6c9d4e812"
down_revision = "c9d4e6f2a3b5"
branch_labels = None
depends_on = None

TABLE = "sourcing_lots"


def upgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    if not inspector.has_table("sourcing_lots"):
        op.create_table(
            "sourcing_lots",
            sa.Column("id", sa.String(length=128), primary_key=True, nullable=False),
            sa.Column("supplier", sa.String(length=40), nullable=False),
            sa.Column("external_id", sa.String(length=80), nullable=False),
            sa.Column("slug", sa.String(length=255), nullable=False),
            sa.Column("url", sa.String(length=500), nullable=False),
            sa.Column("title", sa.String(length=300), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False),
            sa.Column("category", sa.String(length=80), nullable=False),
            sa.Column("department", sa.String(length=80), nullable=False),
            sa.Column("grade", sa.String(length=16), nullable=False),
            sa.Column("seller_handle", sa.String(length=120), nullable=False),
            sa.Column("seller_state", sa.String(length=80), nullable=False),
            sa.Column("size_range", sa.String(length=160), nullable=False),
            sa.Column("price_cents", sa.Integer(), nullable=False),
            sa.Column("qty", sa.Integer(), nullable=False),
            sa.Column("weight_oz", sa.Integer(), nullable=True),
            sa.Column("box_count", sa.Integer(), nullable=False),
            sa.Column("est_shipping_cents", sa.Integer(), nullable=False),
            sa.Column("est_landed_cents", sa.Integer(), nullable=False),
            sa.Column("est_landed_per_pc_cents", sa.Integer(), nullable=False),
            sa.Column("saves_count", sa.Integer(), nullable=False),
            sa.Column("posted_at", sa.String(length=64), nullable=True),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("images_json", sa.JSON(), nullable=False),
            sa.Column("videos_json", sa.JSON(), nullable=False),
            sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("supplier", "external_id", name="uq_sourcing_lots_supplier_external_id"),
        )
        op.create_index("ix_sourcing_lots_supplier_status", "sourcing_lots", ["supplier", "status"])
        op.create_index(
            "ix_sourcing_lots_landed_per_pc",
            "sourcing_lots",
            ["supplier", "status", "est_landed_per_pc_cents"],
        )

    if connection.dialect.name == "postgresql":
        _postgres_rls(connection)


def _postgres_rls(connection: sa.Connection) -> None:
    op.execute(f'ALTER TABLE public."{TABLE}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'REVOKE ALL ON public."{TABLE}" FROM PUBLIC, anteroom_seller')
    for role in ("anon", "authenticated"):
        if connection.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}):
            op.execute(f'REVOKE ALL ON public."{TABLE}" FROM {role}')
    op.execute(f'GRANT SELECT ON public."{TABLE}" TO anteroom_seller')
    op.execute(f'DROP POLICY IF EXISTS shared_read ON public."{TABLE}"')
    op.execute(f'CREATE POLICY shared_read ON public."{TABLE}" FOR SELECT TO anteroom_seller USING (true)')
    if connection.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = 'anteroom_api'")):
        op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON public."{TABLE}" TO anteroom_api')
        op.execute(f'DROP POLICY IF EXISTS api_access ON public."{TABLE}"')
        op.execute(
            f'CREATE POLICY api_access ON public."{TABLE}" FOR ALL TO anteroom_api USING (true) WITH CHECK (true)'
        )


def downgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        op.execute(f'DROP POLICY IF EXISTS shared_read ON public."{TABLE}"')
        op.execute(f'DROP POLICY IF EXISTS api_access ON public."{TABLE}"')
    op.drop_table(TABLE)
