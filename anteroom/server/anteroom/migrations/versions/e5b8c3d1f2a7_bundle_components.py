"""Bundle component links.

Revision ID: e5b8c3d1f2a7
Revises: 7d3f9a1c5e2b
Create Date: 2026-12-15 05:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "e5b8c3d1f2a7"
down_revision = "7d3f9a1c5e2b"
branch_labels = None
depends_on = None

LOCAL_OWNER = "00000000-0000-0000-0000-000000000000"
TABLE = "bundle_components"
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
    created = TABLE not in set(inspector.get_table_names())
    if created:
        op.create_table(
            "bundle_components",
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("user_id", sa.String(36), nullable=False, server_default=LOCAL_OWNER),
            sa.Column("bundle_conversation_id", sa.String(), nullable=False),
            sa.Column("component_conversation_id", sa.String(), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("cost_cents", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "bundle_conversation_id", "component_conversation_id",
                                name="uq_bundle_components_owner_bundle_item"),
            sa.UniqueConstraint("user_id", "component_conversation_id",
                                name="uq_bundle_components_owner_component"),
            sa.UniqueConstraint("user_id", "id", name="uq_bundle_components_seller_id"),
            sa.ForeignKeyConstraint(["bundle_conversation_id"], ["conversations.id"], ondelete="CASCADE",
                                    name="fk_bundle_components_bundle"),
            sa.ForeignKeyConstraint(["component_conversation_id"], ["conversations.id"], ondelete="CASCADE",
                                    name="fk_bundle_components_component"),
            sa.ForeignKeyConstraint(["user_id", "bundle_conversation_id"], ["conversations.user_id", "conversations.id"],
                                    name="fk_bundle_components_seller_bundle", deferrable=True, initially="DEFERRED"),
            sa.ForeignKeyConstraint(["user_id", "component_conversation_id"], ["conversations.user_id", "conversations.id"],
                                    name="fk_bundle_components_seller_component", deferrable=True, initially="DEFERRED"),
        )
        op.create_index("ix_bundle_components_user_id", "bundle_components", ["user_id"])
        op.create_index("ix_bundle_components_bundle", "bundle_components", ["bundle_conversation_id"])
        op.create_index("ix_bundle_components_component", "bundle_components", ["component_conversation_id"])
        if bind.dialect.name == "postgresql":
            _enable_rls(bind)


def downgrade() -> None:
    op.drop_table(TABLE)
