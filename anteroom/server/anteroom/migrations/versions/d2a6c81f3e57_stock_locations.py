"""Stock locations and the item's stock location.

Revision ID: d2a6c81f3e57
Revises: c7e4a9b2f108
Create Date: 2026-11-29 20:10:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "d2a6c81f3e57"
down_revision = "c7e4a9b2f108"
branch_labels = None
depends_on = None

OWNER = (
    "user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
    "AND user_id <> '00000000-0000-0000-0000-000000000000'"
)
LOCAL_OWNER = "00000000-0000-0000-0000-000000000000"
TABLE = "stock_locations"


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
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(36), nullable=False, server_default=LOCAL_OWNER),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("postal_code", sa.String(5), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "id", name="uq_stock_locations_seller_id"),
        sa.UniqueConstraint("user_id", "name", name="uq_stock_locations_seller_name"),
    )
    op.create_index("ix_stock_locations_user_id", TABLE, ["user_id"])
    with op.batch_alter_table("conversations") as batch:
        batch.add_column(sa.Column("stock_location_id", sa.String(), nullable=True))
        batch.create_foreign_key(
            "fk_conversations_stock_location_id", TABLE, ["stock_location_id"], ["id"], ondelete="SET NULL",
        )
        batch.create_foreign_key(
            "fk_conversations_seller_stock_location_id", TABLE,
            ["user_id", "stock_location_id"], ["user_id", "id"], deferrable=True, initially="DEFERRED",
        )
        batch.create_index("ix_conversations_stock_location_id", ["stock_location_id"])
    if bind.dialect.name == "postgresql":
        _enable_rls(bind)


def downgrade() -> None:
    with op.batch_alter_table("conversations") as batch:
        batch.drop_index("ix_conversations_stock_location_id")
        batch.drop_constraint("fk_conversations_seller_stock_location_id", type_="foreignkey")
        batch.drop_constraint("fk_conversations_stock_location_id", type_="foreignkey")
        batch.drop_column("stock_location_id")
    op.drop_index("ix_stock_locations_user_id", table_name=TABLE)
    op.drop_table(TABLE)
