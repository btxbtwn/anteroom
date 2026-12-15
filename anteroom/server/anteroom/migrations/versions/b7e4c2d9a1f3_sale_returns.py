"""Sale returns: reason, restock, and return shipping.

Revision ID: b7e4c2d9a1f3
Revises: a2f6c9d4e812
Create Date: 2026-12-15 03:30:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "b7e4c2d9a1f3"
down_revision = "a2f6c9d4e812"
branch_labels = None
depends_on = None

LOCAL_OWNER = "00000000-0000-0000-0000-000000000000"
TABLE = "sale_returns"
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
        if bind.scalar(
            sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}
        ):
            op.execute(f'REVOKE ALL ON "{TABLE}" FROM {role}')
    op.execute(f'DROP TRIGGER IF EXISTS account_write_guard ON public."{TABLE}"')
    op.execute(
        f'CREATE TRIGGER account_write_guard BEFORE INSERT OR UPDATE ON public."{TABLE}" '
        "FOR EACH ROW EXECUTE FUNCTION anteroom_private.guard_account_write()"
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    created = TABLE not in set(inspector.get_table_names())
    if created:
        op.create_table(
            TABLE,
            sa.Column("id", sa.String(), nullable=False),
            sa.Column(
                "user_id", sa.String(36), nullable=False, server_default=LOCAL_OWNER
            ),
            sa.Column("sale_id", sa.String(), nullable=False),
            sa.Column("conversation_id", sa.String(), nullable=True),
            sa.Column("reason", sa.String(32), nullable=False),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("returned_condition", sa.String(128), nullable=True),
            sa.Column(
                "refund_cents", sa.BigInteger(), nullable=False, server_default="0"
            ),
            sa.Column(
                "return_shipping_cents",
                sa.BigInteger(),
                nullable=False,
                server_default="0",
            ),
            sa.Column("restock_location_id", sa.String(), nullable=True),
            sa.Column("return_expense_id", sa.String(), nullable=True),
            sa.Column("restocked_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "user_id", "sale_id", name="uq_sale_returns_owner_sale"
            ),
            sa.UniqueConstraint("user_id", "id", name="uq_sale_returns_seller_id"),
            sa.ForeignKeyConstraint(
                ["sale_id"],
                ["marketplace_sales.id"],
                ondelete="CASCADE",
                name="fk_sale_returns_sale_id",
            ),
            sa.ForeignKeyConstraint(
                ["conversation_id"],
                ["conversations.id"],
                ondelete="SET NULL",
                name="fk_sale_returns_conversation_id",
            ),
            sa.ForeignKeyConstraint(
                ["restock_location_id"],
                ["stock_locations.id"],
                ondelete="SET NULL",
                name="fk_sale_returns_restock_location_id",
            ),
            sa.ForeignKeyConstraint(
                ["return_expense_id"],
                ["business_expenses.id"],
                ondelete="SET NULL",
                name="fk_sale_returns_return_expense_id",
            ),
        )
        op.create_index("ix_sale_returns_user_id", TABLE, ["user_id"])
        op.create_index("ix_sale_returns_sale_id", TABLE, ["sale_id"])
        op.create_index("ix_sale_returns_conversation_id", TABLE, ["conversation_id"])
        if bind.dialect.name == "postgresql":
            _enable_rls(bind)


def downgrade() -> None:
    op.drop_table(TABLE)
