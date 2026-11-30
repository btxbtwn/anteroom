"""Stock locations and the item's stock location.

Revision ID: d2a6c81f3e57
Revises: 3f2d884af901
Create Date: 2026-11-29 20:10:00.000000
"""
from __future__ import annotations

from contextlib import nullcontext

from alembic import op
import sqlalchemy as sa


revision = "d2a6c81f3e57"
down_revision = "3f2d884af901"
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
    inspector = sa.inspect(bind)
    postgres = bind.dialect.name == "postgresql"
    # A database from before migrations is built from the models first, so every step checks what is there.
    created = "stock_locations" not in set(inspector.get_table_names())
    if created:
        op.create_table(
            "stock_locations",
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
        op.create_index("ix_stock_locations_user_id", "stock_locations", ["user_id"])

    columns = {col["name"] for col in inspector.get_columns("conversations")}
    foreign_keys = {fk["name"] for fk in inspector.get_foreign_keys("conversations")}
    needs_column = "stock_location_id" not in columns
    needs_fk = "fk_conversations_stock_location_id" not in foreign_keys
    needs_seller_fk = "fk_conversations_seller_stock_location_id" not in foreign_keys
    if needs_column or needs_fk or needs_seller_fk:
        with op.batch_alter_table("conversations") as batch:
            if needs_column:
                batch.add_column(sa.Column("stock_location_id", sa.String(), nullable=True))
            if needs_fk:
                batch.create_foreign_key(
                    "fk_conversations_stock_location_id", "stock_locations", ["stock_location_id"], ["id"],
                    ondelete="SET NULL",
                )
            if needs_seller_fk:
                batch.create_foreign_key(
                    "fk_conversations_seller_stock_location_id", "stock_locations",
                    ["user_id", "stock_location_id"], ["user_id", "id"], deferrable=True, initially="DEFERRED",
                )

    if postgres and created:
        _enable_rls(bind)

    # Build the index on the live conversations table concurrently so listings are never locked.
    inspector = sa.inspect(bind)
    name = "ix_conversations_stock_location_id"
    if postgres:
        valid = bind.scalar(sa.text("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"), {"name": name})
        ready = valid is True
    else:
        valid = None
        ready = name in {index["name"] for index in inspector.get_indexes("conversations")}
    with op.get_context().autocommit_block() if postgres else nullcontext():
        if valid is False:
            op.drop_index(name, table_name="conversations", postgresql_concurrently=True)
        if not ready:
            op.create_index(name, "conversations", ["stock_location_id"], postgresql_concurrently=True)


def downgrade() -> None:
    op.drop_index("ix_conversations_stock_location_id", table_name="conversations")
    with op.batch_alter_table("conversations") as batch:
        batch.drop_constraint("fk_conversations_seller_stock_location_id", type_="foreignkey")
        batch.drop_constraint("fk_conversations_stock_location_id", type_="foreignkey")
        batch.drop_column("stock_location_id")
    op.drop_index("ix_stock_locations_user_id", table_name="stock_locations")
    op.drop_table("stock_locations")
