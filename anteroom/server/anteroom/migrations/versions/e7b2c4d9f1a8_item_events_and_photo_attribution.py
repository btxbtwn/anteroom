"""Add append-only item_events table, photo upload metadata, and approval decided_by (#2551).

Revision ID: e7b2c4d9f1a8
Revises: c81d5e4b2903
Create Date: 2026-12-17 01:30:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "e7b2c4d9f1a8"
down_revision = "c81d5e4b2903"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "item_events" not in tables:
        op.create_table(
            "item_events",
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("conversation_id", sa.String(), nullable=False),
            sa.Column("action", sa.String(64), nullable=False),
            sa.Column("actor_user_id", sa.String(36), nullable=True),
            sa.Column("actor_type", sa.String(24), nullable=False, server_default="user"),
            sa.Column("actor_label", sa.String(120), nullable=False, server_default=""),
            sa.Column("surface", sa.String(32), nullable=False, server_default="unknown"),
            sa.Column("connection_id", sa.String(64), nullable=True),
            sa.Column("marketplace", sa.String(32), nullable=True),
            sa.Column("job_id", sa.String(64), nullable=True),
            sa.Column("payload_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column(
                "user_id",
                sa.String(36),
                nullable=False,
                server_default="00000000-0000-0000-0000-000000000000",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(
                ["user_id", "conversation_id"],
                ["conversations.user_id", "conversations.id"],
                name="fk_item_events_seller_conversation_id",
                ondelete="CASCADE",
                deferrable=True,
                initially="DEFERRED",
            ),
        )
        op.create_index("ix_item_events_user_id", "item_events", ["user_id"])
        op.create_index("ix_item_events_conversation_id", "item_events", ["conversation_id"])
        # Same key order as the model so Alembic comparison matches on SQLite and
        # Postgres; a backwards index scan serves ``ORDER BY created_at DESC``.
        op.create_index(
            "ix_item_events_conversation_created",
            "item_events",
            ["user_id", "conversation_id", "created_at"],
        )

    photo_cols = {c["name"] for c in inspector.get_columns("photos")} if "photos" in tables else set()
    if "photos" in tables:
        if "uploaded_by" not in photo_cols:
            op.add_column("photos", sa.Column("uploaded_by", sa.String(120), nullable=True))
        if "upload_surface" not in photo_cols:
            op.add_column("photos", sa.Column("upload_surface", sa.String(32), nullable=True))
        if "taken_at" not in photo_cols:
            op.add_column("photos", sa.Column("taken_at", sa.DateTime(), nullable=True))

    approval_cols = (
        {c["name"] for c in inspector.get_columns("automation_approvals")}
        if "automation_approvals" in tables
        else set()
    )
    if "automation_approvals" in tables and "decided_by" not in approval_cols:
        op.add_column("automation_approvals", sa.Column("decided_by", sa.String(120), nullable=True))

    if bind.dialect.name == "postgresql":
        owner = (
            "user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
            "AND user_id <> '00000000-0000-0000-0000-000000000000'"
        )
        op.execute("ALTER TABLE public.item_events ENABLE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS seller_owner ON public.item_events")
        op.execute(
            f"CREATE POLICY seller_owner ON public.item_events AS RESTRICTIVE FOR ALL TO PUBLIC "
            f"USING ({owner}) WITH CHECK ({owner})"
        )
        op.execute("DROP POLICY IF EXISTS seller_access ON public.item_events")
        op.execute(
            "CREATE POLICY seller_access ON public.item_events FOR ALL TO anteroom_seller "
            "USING (true) WITH CHECK (true)"
        )
        op.execute("REVOKE ALL ON TABLE public.item_events FROM PUBLIC")
        for role in ("anon", "authenticated"):
            if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}):
                op.execute(f"REVOKE ALL ON TABLE public.item_events FROM {role}")
        op.execute("GRANT SELECT, INSERT, DELETE ON TABLE public.item_events TO anteroom_seller")
        op.execute("DROP TRIGGER IF EXISTS account_write_guard ON public.item_events")
        op.execute(
            "CREATE TRIGGER account_write_guard BEFORE INSERT OR UPDATE ON public.item_events "
            "FOR EACH ROW EXECUTE FUNCTION anteroom_private.guard_account_write()"
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "automation_approvals" in tables:
        approval_cols = {c["name"] for c in inspector.get_columns("automation_approvals")}
        if "decided_by" in approval_cols:
            op.drop_column("automation_approvals", "decided_by")

    if "photos" in tables:
        photo_cols = {c["name"] for c in inspector.get_columns("photos")}
        for col in ("taken_at", "upload_surface", "uploaded_by"):
            if col in photo_cols:
                op.drop_column("photos", col)

    if "item_events" in tables:
        if bind.dialect.name == "postgresql":
            op.execute("DROP TRIGGER IF EXISTS account_write_guard ON public.item_events")
        op.drop_table("item_events")
