"""Verified marketplace account connections, connection_id on listings/sales, and ended listing history.

Revision ID: c7e4a9b2f108
Revises: 8afbfbc151dd
Create Date: 2026-11-29 08:05:00.000000
"""
from __future__ import annotations

from contextlib import nullcontext

from alembic import op
import sqlalchemy as sa


revision = "c7e4a9b2f108"
down_revision = "8afbfbc151dd"
branch_labels = None
depends_on = None

OWNER = (
    "user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
    "AND user_id <> '00000000-0000-0000-0000-000000000000'"
)
LOCAL_OWNER = "00000000-0000-0000-0000-000000000000"
NEW_TABLES = ("marketplace_connections", "marketplace_listing_history")

ACTIVE_STATES_SQL = "state IN ('saving', 'publishing', 'updating', 'unknown', 'published', 'pending_review')"


def _has_index(inspector, table: str, name: str) -> bool:
    return name in {idx["name"] for idx in inspector.get_indexes(table)}


def _has_fk(inspector, table: str, name: str) -> bool:
    return name in {fk["name"] for fk in inspector.get_foreign_keys(table)}


def _has_unique(inspector, table: str, name: str) -> bool:
    return name in {uq["name"] for uq in inspector.get_unique_constraints(table)}


def _enable_rls(bind, table: str) -> None:
    op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
    op.execute(
        f'CREATE POLICY seller_owner ON "{table}" AS RESTRICTIVE FOR ALL TO PUBLIC '
        f"USING ({OWNER}) WITH CHECK ({OWNER})"
    )
    op.execute(
        f'CREATE POLICY seller_access ON "{table}" FOR ALL TO anteroom_seller '
        "USING (true) WITH CHECK (true)"
    )
    op.execute(f'REVOKE ALL ON "{table}" FROM PUBLIC')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON "{table}" TO anteroom_seller')
    for role in ("anon", "authenticated"):
        if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}):
            op.execute(f'REVOKE ALL ON "{table}" FROM {role}')
    op.execute(f'DROP TRIGGER IF EXISTS account_write_guard ON public."{table}"')
    op.execute(
        f'CREATE TRIGGER account_write_guard BEFORE INSERT OR UPDATE ON public."{table}" '
        "FOR EACH ROW EXECUTE FUNCTION anteroom_private.guard_account_write()"
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "marketplace_connections" not in tables:
        op.create_table(
            "marketplace_connections",
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("user_id", sa.String(36), nullable=False, server_default=LOCAL_OWNER),
            sa.Column("marketplace", sa.String(32), nullable=False),
            sa.Column("account_id", sa.String(128), nullable=False),
            sa.Column("external_user_id", sa.String(128), nullable=True),
            sa.Column("label", sa.String(255), nullable=True),
            sa.Column("status", sa.String(32), nullable=False, server_default="active"),
            sa.Column("connected_at", sa.DateTime(), nullable=False),
            sa.Column("disconnected_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "id", name="uq_marketplace_connections_seller_id"),
            sa.UniqueConstraint("user_id", "marketplace", "account_id", name="uq_marketplace_connections_account"),
        )
        op.create_index("ix_marketplace_connections_user_id", "marketplace_connections", ["user_id"])
        op.create_index(
            "ix_marketplace_connections_owner_market_status",
            "marketplace_connections",
            ["user_id", "marketplace", "status"],
        )

    if "marketplace_listing_history" not in tables:
        op.create_table(
            "marketplace_listing_history",
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("user_id", sa.String(36), nullable=False, server_default=LOCAL_OWNER),
            sa.Column("conversation_id", sa.String(), sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False),
            sa.Column("marketplace", sa.String(32), nullable=False),
            sa.Column(
                "connection_id",
                sa.String(),
                sa.ForeignKey("marketplace_connections.id", ondelete="SET NULL", name="fk_marketplace_listing_history_connection_id"),
                nullable=True,
            ),
            sa.Column("listing_id", sa.String(), nullable=True),
            sa.Column("listing_url", sa.String(), nullable=True),
            sa.Column("ebay_sku", sa.String(), nullable=True),
            sa.Column("ebay_offer_id", sa.String(), nullable=True),
            sa.Column("ebay_listing_id", sa.String(), nullable=True),
            sa.Column("etsy_shop_id", sa.String(), nullable=True),
            sa.Column("listed_price", sa.Float(), nullable=True),
            sa.Column("listed_at", sa.DateTime(), nullable=True),
            sa.Column("ended_at", sa.DateTime(), nullable=False),
            sa.Column("end_reason", sa.String(32), nullable=False, server_default="delisted"),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(
                ["user_id", "conversation_id"],
                ["conversations.user_id", "conversations.id"],
                name="fk_marketplace_listing_history_seller_conversation_id",
                deferrable=True,
                initially="DEFERRED",
            ),
            sa.ForeignKeyConstraint(
                ["user_id", "connection_id"],
                ["marketplace_connections.user_id", "marketplace_connections.id"],
                name="fk_marketplace_listing_history_seller_connection_id",
                deferrable=True,
                initially="DEFERRED",
            ),
        )
        op.create_index("ix_marketplace_listing_history_user_id", "marketplace_listing_history", ["user_id"])
        op.create_index("ix_marketplace_listing_history_conversation_id", "marketplace_listing_history", ["conversation_id"])
        op.create_index("ix_marketplace_listing_history_connection_id", "marketplace_listing_history", ["connection_id"])
        op.create_index(
            "ix_marketplace_listing_history_item_market",
            "marketplace_listing_history",
            ["conversation_id", "marketplace"],
        )
        op.create_index(
            "ix_marketplace_listing_history_market_listing",
            "marketplace_listing_history",
            ["marketplace", "listing_id"],
        )

    # Update marketplace_listings: add connection_id, replace single-row unique with per-connection + active unique indexes.
    ml_cols = {col["name"] for col in inspector.get_columns("marketplace_listings")}
    ml_needs_col = "connection_id" not in ml_cols
    ml_has_old_uq = _has_unique(inspector, "marketplace_listings", "uq_marketplace_listings_item")
    ml_needs_fk = not _has_fk(inspector, "marketplace_listings", "fk_marketplace_listings_connection_id")
    ml_needs_seller_fk = not _has_fk(inspector, "marketplace_listings", "fk_marketplace_listings_seller_connection_id")

    if ml_needs_col or ml_has_old_uq or ml_needs_fk or ml_needs_seller_fk:
        with op.batch_alter_table("marketplace_listings") as batch:
            if ml_needs_col:
                batch.add_column(sa.Column("connection_id", sa.String(), nullable=True))
            if ml_has_old_uq:
                batch.drop_constraint("uq_marketplace_listings_item", type_="unique")
            if ml_needs_fk:
                batch.create_foreign_key(
                    "fk_marketplace_listings_connection_id",
                    "marketplace_connections",
                    ["connection_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
            if ml_needs_seller_fk:
                batch.create_foreign_key(
                    "fk_marketplace_listings_seller_connection_id",
                    "marketplace_connections",
                    ["user_id", "connection_id"],
                    ["user_id", "id"],
                    deferrable=True,
                    initially="DEFERRED",
                )

    inspector = sa.inspect(bind)
    postgres = bind.dialect.name == "postgresql"

    def _index_ready(table: str, name: str) -> bool:
        if postgres:
            valid = op.get_bind().scalar(
                sa.text("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"),
                {"name": name},
            )
            if valid is False:
                op.drop_index(name, table_name=table, postgresql_concurrently=True)
            return valid is True
        return _has_index(inspector, table, name)

    # Update marketplace_sales: add connection_id + FKs before autocommit concurrent index builds.
    ms_cols = {col["name"] for col in inspector.get_columns("marketplace_sales")}
    ms_needs_col = "connection_id" not in ms_cols
    ms_needs_fk = not _has_fk(inspector, "marketplace_sales", "fk_marketplace_sales_connection_id")
    ms_needs_seller_fk = not _has_fk(inspector, "marketplace_sales", "fk_marketplace_sales_seller_connection_id")

    if ms_needs_col or ms_needs_fk or ms_needs_seller_fk:
        with op.batch_alter_table("marketplace_sales") as batch:
            if ms_needs_col:
                batch.add_column(sa.Column("connection_id", sa.String(), nullable=True))
            if ms_needs_fk:
                batch.create_foreign_key(
                    "fk_marketplace_sales_connection_id",
                    "marketplace_connections",
                    ["connection_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
            if ms_needs_seller_fk:
                batch.create_foreign_key(
                    "fk_marketplace_sales_seller_connection_id",
                    "marketplace_connections",
                    ["user_id", "connection_id"],
                    ["user_id", "id"],
                    deferrable=True,
                    initially="DEFERRED",
                )

    if postgres:
        for table in NEW_TABLES:
            _enable_rls(bind, table)

    # Build indexes on existing tables concurrently on Postgres so live traffic is never locked.
    inspector = sa.inspect(bind)
    with op.get_context().autocommit_block() if postgres else nullcontext():
        if not _index_ready("marketplace_listings", "ix_marketplace_listings_connection_id"):
            op.create_index(
                "ix_marketplace_listings_connection_id",
                "marketplace_listings",
                ["connection_id"],
                postgresql_concurrently=True,
            )
        if not _index_ready("marketplace_listings", "uq_marketplace_listings_item_connection"):
            op.create_index(
                "uq_marketplace_listings_item_connection",
                "marketplace_listings",
                ["conversation_id", "marketplace", "connection_id"],
                unique=True,
                sqlite_where=sa.text("connection_id IS NOT NULL"),
                postgresql_where=sa.text("connection_id IS NOT NULL"),
                postgresql_concurrently=True,
            )
        if not _index_ready("marketplace_listings", "uq_marketplace_listings_item_unconnected"):
            op.create_index(
                "uq_marketplace_listings_item_unconnected",
                "marketplace_listings",
                ["conversation_id", "marketplace"],
                unique=True,
                sqlite_where=sa.text("connection_id IS NULL"),
                postgresql_where=sa.text("connection_id IS NULL"),
                postgresql_concurrently=True,
            )
        if not _index_ready("marketplace_listings", "uq_marketplace_listings_active_item"):
            op.create_index(
                "uq_marketplace_listings_active_item",
                "marketplace_listings",
                ["conversation_id", "marketplace"],
                unique=True,
                sqlite_where=sa.text(ACTIVE_STATES_SQL),
                postgresql_where=sa.text(ACTIVE_STATES_SQL),
                postgresql_concurrently=True,
            )
        if not _index_ready("marketplace_sales", "ix_marketplace_sales_connection_id"):
            op.create_index(
                "ix_marketplace_sales_connection_id",
                "marketplace_sales",
                ["connection_id"],
                postgresql_concurrently=True,
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # Refuse before running any DDL if multi-connection rows or retained listing history
    # would be lost or prevent restoring uq_marketplace_listings_item (critical on SQLite,
    # where DDL is not transactional).
    if "marketplace_listings" in tables:
        has_duplicate = bind.scalar(
            sa.text(
                "SELECT 1 FROM marketplace_listings "
                "GROUP BY conversation_id, marketplace HAVING COUNT(*) > 1 LIMIT 1"
            )
        )
        if has_duplicate is not None:
            raise RuntimeError(
                "Marketplace connection schema cannot be downgraded without data loss; restore a pre-upgrade backup"
            )
    if "marketplace_listing_history" in tables:
        has_history = bind.scalar(sa.text("SELECT 1 FROM marketplace_listing_history LIMIT 1"))
        if has_history is not None:
            raise RuntimeError(
                "Marketplace connection schema cannot be downgraded without data loss; restore a pre-upgrade backup"
            )

    if "marketplace_sales" in tables:
        if _has_index(inspector, "marketplace_sales", "ix_marketplace_sales_connection_id"):
            op.drop_index("ix_marketplace_sales_connection_id", table_name="marketplace_sales")
        ms_cols = {col["name"] for col in inspector.get_columns("marketplace_sales")}
        ms_has_fk = _has_fk(inspector, "marketplace_sales", "fk_marketplace_sales_connection_id")
        ms_has_seller_fk = _has_fk(inspector, "marketplace_sales", "fk_marketplace_sales_seller_connection_id")
        if "connection_id" in ms_cols or ms_has_fk or ms_has_seller_fk:
            with op.batch_alter_table("marketplace_sales") as batch:
                if ms_has_seller_fk:
                    batch.drop_constraint("fk_marketplace_sales_seller_connection_id", type_="foreignkey")
                if ms_has_fk:
                    batch.drop_constraint("fk_marketplace_sales_connection_id", type_="foreignkey")
                if "connection_id" in ms_cols:
                    batch.drop_column("connection_id")

    if "marketplace_listings" in tables:
        for idx in (
            "uq_marketplace_listings_active_item",
            "uq_marketplace_listings_item_unconnected",
            "uq_marketplace_listings_item_connection",
            "ix_marketplace_listings_connection_id",
        ):
            if _has_index(inspector, "marketplace_listings", idx):
                op.drop_index(idx, table_name="marketplace_listings")
        ml_cols = {col["name"] for col in inspector.get_columns("marketplace_listings")}
        ml_has_fk = _has_fk(inspector, "marketplace_listings", "fk_marketplace_listings_connection_id")
        ml_has_seller_fk = _has_fk(inspector, "marketplace_listings", "fk_marketplace_listings_seller_connection_id")
        ml_has_old_uq = _has_unique(inspector, "marketplace_listings", "uq_marketplace_listings_item")
        if "connection_id" in ml_cols or ml_has_fk or ml_has_seller_fk or not ml_has_old_uq:
            with op.batch_alter_table("marketplace_listings") as batch:
                if ml_has_seller_fk:
                    batch.drop_constraint("fk_marketplace_listings_seller_connection_id", type_="foreignkey")
                if ml_has_fk:
                    batch.drop_constraint("fk_marketplace_listings_connection_id", type_="foreignkey")
                if "connection_id" in ml_cols:
                    batch.drop_column("connection_id")
                if not ml_has_old_uq:
                    batch.create_unique_constraint(
                        "uq_marketplace_listings_item",
                        ["conversation_id", "marketplace"],
                    )

    if "marketplace_listing_history" in tables:
        op.drop_table("marketplace_listing_history")
    if "marketplace_connections" in tables:
        op.drop_table("marketplace_connections")
