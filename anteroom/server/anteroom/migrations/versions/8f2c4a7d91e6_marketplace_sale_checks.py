"""Track the last successful sale check per marketplace.

Revision ID: 8f2c4a7d91e6
Revises: e7c3a1f9b2d4
Create Date: 2026-12-15 23:30:00.000000

Also joins the two heads main gained from #3015 and #3017.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "8f2c4a7d91e6"
down_revision = "e7c3a1f9b2d4"
branch_labels = None
depends_on = None

TABLE = "marketplace_sale_checks"
LOCAL_OWNER = "00000000-0000-0000-0000-000000000000"
OWNER = (
    "user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
    "AND user_id <> '00000000-0000-0000-0000-000000000000'"
)


def _enable_rls(bind) -> None:
    op.execute(f'ALTER TABLE "{TABLE}" ENABLE ROW LEVEL SECURITY')
    op.execute(
        f'CREATE POLICY seller_owner ON "{TABLE}" AS RESTRICTIVE FOR ALL TO PUBLIC '
        f"USING ({OWNER}) WITH CHECK ({OWNER})"
    )
    op.execute(
        f'CREATE POLICY seller_access ON "{TABLE}" FOR ALL TO anteroom_seller '
        "USING (true) WITH CHECK (true)"
    )
    op.execute(f'REVOKE ALL ON "{TABLE}" FROM PUBLIC')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON "{TABLE}" TO anteroom_seller')
    for role in ("anon", "authenticated"):
        if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}):
            op.execute(f'REVOKE ALL ON "{TABLE}" FROM {role}')
    op.execute(f'DROP TRIGGER IF EXISTS account_write_guard ON public."{TABLE}"')
    op.execute(
        f'CREATE TRIGGER account_write_guard BEFORE INSERT OR UPDATE ON public."{TABLE}" '
        "FOR EACH ROW EXECUTE FUNCTION anteroom_private.guard_account_write()"
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE not in set(inspector.get_table_names()):
        op.create_table(
            "marketplace_sale_checks",
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("user_id", sa.String(36), nullable=False, server_default=LOCAL_OWNER),
            sa.Column("marketplace", sa.String(32), nullable=False),
            sa.Column("last_success_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "marketplace", name="uq_marketplace_sale_checks_owner_market"),
        )
        op.create_index("ix_marketplace_sale_checks_user_id", "marketplace_sale_checks", ["user_id"])
        if bind.dialect.name == "postgresql":
            _enable_rls(bind)


def downgrade() -> None:
    if TABLE in set(sa.inspect(op.get_bind()).get_table_names()):
        op.drop_table(TABLE)
