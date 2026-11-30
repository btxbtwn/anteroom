"""Discover sellers with listings for the hosted revision retention worker."""
import sqlalchemy as sa
from alembic import op

revision = "3f2d884af901"
down_revision = "c7e4a9b2f108"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute("""
        CREATE FUNCTION anteroom_private.revision_retention_owners(after_owner text)
        RETURNS TABLE(owner_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path='' AS $$
            SELECT DISTINCT listing.user_id::text FROM public.listings AS listing
            WHERE listing.user_id > after_owner
              AND listing.user_id <> '00000000-0000-0000-0000-000000000000'
            ORDER BY 1 LIMIT 32
        $$;
        REVOKE ALL ON FUNCTION anteroom_private.revision_retention_owners(text) FROM PUBLIC, anteroom_seller;
    """)
    if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname='anteroom_api'")):
        op.execute("GRANT EXECUTE ON FUNCTION anteroom_private.revision_retention_owners(text) TO anteroom_api")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION anteroom_private.revision_retention_owners(text)")
