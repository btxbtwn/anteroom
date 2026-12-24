"""Add composite indexes for sale sync, cover photos, duplicate photo checks, and latest-job lookups.

Revision ID: d8e3f1a6b4c9
Revises: d7e4b2a1c908
"""
from contextlib import nullcontext

from alembic import op
import sqlalchemy as sa


revision = "d8e3f1a6b4c9"
down_revision = "d7e4b2a1c908"
branch_labels = None
depends_on = None


INDEXES: tuple[tuple[str, str, list[str]], ...] = (
    ("ix_marketplace_sales_owner_market_listing", "marketplace_sales", ["user_id", "marketplace", "listing_id"]),
    ("ix_marketplace_listings_owner_market_listing", "marketplace_listings", ["user_id", "marketplace", "listing_id"]),
    ("ix_photos_owner_checksum", "photos", ["user_id", "checksum"]),
    ("ix_photos_owner_conv_market_order", "photos", ["user_id", "conversation_id", "marketplace", "display_order", "id"]),
    ("ix_jobs_owner_conv_created", "jobs", ["user_id", "conversation_id", "created_at", "id"]),
)


def upgrade() -> None:
    bind = op.get_bind()
    postgres = bind.dialect.name == "postgresql"
    inspector = None if postgres else sa.inspect(bind)
    for name, table, columns in INDEXES:
        if not postgres:
            assert inspector is not None
            if name in {index["name"] for index in inspector.get_indexes(table)}:
                continue
        with op.get_context().autocommit_block() if postgres else nullcontext():
            if postgres:
                valid = op.get_bind().execute(
                    sa.text("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"),
                    {"name": name},
                ).scalar_one_or_none()
                if valid is True:
                    continue
                if valid is False:
                    op.drop_index(name, table_name=table, postgresql_concurrently=True)
            op.create_index(name, table, columns, postgresql_concurrently=True)


def downgrade() -> None:
    postgres = op.get_bind().dialect.name == "postgresql"
    for name, table, _columns in reversed(INDEXES):
        with op.get_context().autocommit_block() if postgres else nullcontext():
            op.drop_index(name, table_name=table, if_exists=postgres, postgresql_concurrently=True)
