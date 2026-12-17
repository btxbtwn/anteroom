"""Seller-controlled preparation, relist candidates, and marketplace refresh cycles."""

from contextlib import nullcontext

import sqlalchemy as sa
from alembic import op

revision = "c81d5e4b2903"
down_revision = "c8f4a2e9d613"
branch_labels = None
depends_on = None

INDEX_NAME = "uq_plan_usage_preparation"
OWNER = ("user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
         "AND user_id <> '00000000-0000-0000-0000-000000000000'")


def _protect_table(bind, table: str) -> None:
    op.execute(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'REVOKE ALL ON public."{table}" FROM PUBLIC')
    for role in ('anon', 'authenticated'):
        if bind.scalar(sa.text('SELECT 1 FROM pg_roles WHERE rolname=:role'), {'role': role}):
            op.execute(f'REVOKE ALL ON public."{table}" FROM {role}')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON public."{table}" TO anteroom_seller')
    op.execute(f'DROP POLICY IF EXISTS seller_owner ON public."{table}"')
    op.execute(
        f'CREATE POLICY seller_owner ON public."{table}" AS RESTRICTIVE FOR ALL TO PUBLIC '
        f'USING ({OWNER}) WITH CHECK ({OWNER})'
    )
    op.execute(f'DROP POLICY IF EXISTS seller_access ON public."{table}"')
    op.execute(
        f'CREATE POLICY seller_access ON public."{table}" FOR ALL TO anteroom_seller '
        'USING (true) WITH CHECK (true)'
    )
    op.execute(f'DROP TRIGGER IF EXISTS account_write_guard ON public."{table}"')
    op.execute(
        f'CREATE TRIGGER account_write_guard BEFORE INSERT OR UPDATE ON public."{table}" '
        'FOR EACH ROW EXECUTE FUNCTION anteroom_private.guard_account_write()'
    )


def upgrade() -> None:
    bind = op.get_bind()
    postgres = bind.dialect.name == "postgresql"
    inspector = sa.inspect(bind)
    # Legacy database adoption can create tables from the current metadata first.
    tables = set(inspector.get_table_names())
    if "candidate" not in {col["name"] for col in inspector.get_columns("marketplace_relist_logs")}:
        op.add_column("marketplace_relist_logs", sa.Column("candidate", sa.JSON(), nullable=True))
    rule_columns = {c["name"] for c in inspector.get_columns("marketplace_relist_rules")}
    for column in (
        sa.Column("refresh_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("replace_locked_copy", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("max_refresh_cycles", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("max_regenerations_per_day", sa.Integer(), nullable=False, server_default="1"),
    ):
        if column.name not in rule_columns:
            op.add_column("marketplace_relist_rules", column)
    if "preparation_daily_cap" not in {c["name"] for c in inspector.get_columns("relist_schedule_cadences")}:
        op.add_column(
            "relist_schedule_cadences",
            sa.Column("preparation_daily_cap", sa.Integer(), nullable=False, server_default="10"),
        )

    if "listing_refreshes" not in tables:
        op.create_table(
            "listing_refreshes",
            sa.Column("user_id", sa.String(36), nullable=False, server_default="00000000-0000-0000-0000-000000000000"),
            sa.Column("id", sa.String(), primary_key=True, nullable=False),
            sa.Column("conversation_id", sa.String(), nullable=False),
            sa.Column("source_revision_id", sa.String(), nullable=False),
            sa.Column("input_fingerprint", sa.String(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("copy_json", sa.JSON(none_as_null=True), nullable=True),
            sa.Column("copy_at", sa.DateTime(), nullable=True),
            sa.Column("midpoint", sa.Float(), nullable=True),
            sa.Column("price", sa.Float(), nullable=True),
            sa.Column("comps_at", sa.DateTime(), nullable=True),
            sa.Column("task_id", sa.String(), nullable=True),
            sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
            sa.Column("next_attempt_at", sa.DateTime(), nullable=True),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("published_revision_id", sa.String(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
            sa.UniqueConstraint("user_id", "conversation_id", name="uq_listing_refreshes_item"),
            sa.ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
                name="fk_listing_refreshes_seller_conversation_id", deferrable=True, initially="DEFERRED"),
            sa.UniqueConstraint("user_id", "conversation_id", "id", name="uq_listing_refreshes_source"),
            sa.CheckConstraint("attempts >= 0", name="ck_listing_refreshes_attempts"),
        )
        op.create_index("ix_listing_refreshes_user_id", "listing_refreshes", ["user_id"])
        op.create_index("ix_listing_refreshes_conversation_id", "listing_refreshes", ["conversation_id"])
        op.create_index("ix_listing_refreshes_owner_status", "listing_refreshes", ["user_id", "status", "next_attempt_at"])

    if "marketplace_refreshes" not in tables:
        op.create_table(
            "marketplace_refreshes",
            sa.Column("user_id", sa.String(36), nullable=False, server_default="00000000-0000-0000-0000-000000000000"),
            sa.Column("id", sa.String(), primary_key=True, nullable=False),
            sa.Column("conversation_id", sa.String(), nullable=False),
            sa.Column("marketplace", sa.String(32), nullable=False),
            sa.Column("listing_id", sa.String(), nullable=False),
            sa.Column("refresh_id", sa.String(), nullable=False),
            sa.Column("source_revision_id", sa.String(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("cycles", sa.Integer(), server_default="0", nullable=False),
            sa.Column("extra_cycles", sa.Integer(), server_default="0", nullable=False),
            sa.Column("attempt_id", sa.String(), nullable=True),
            sa.Column("completed_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
            sa.UniqueConstraint("user_id", "conversation_id", "marketplace", name="uq_marketplace_refreshes_item"),
            sa.ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
                name="fk_marketplace_refreshes_seller_conversation_id", deferrable=True, initially="DEFERRED"),
            sa.ForeignKeyConstraint(["user_id", "conversation_id", "refresh_id"],
                ["listing_refreshes.user_id", "listing_refreshes.conversation_id", "listing_refreshes.id"],
                name="fk_marketplace_refreshes_source", ondelete="CASCADE"),
            sa.CheckConstraint("cycles >= 0 AND extra_cycles >= 0", name="ck_marketplace_refreshes_cycles"),
        )
        op.create_index("ix_marketplace_refreshes_user_id", "marketplace_refreshes", ["user_id"])
        op.create_index("ix_marketplace_refreshes_conversation_id", "marketplace_refreshes", ["conversation_id"])
        op.create_index("ix_marketplace_refreshes_owner_status", "marketplace_refreshes", ["user_id", "marketplace", "status", "completed_at"])
        op.create_index("ix_marketplace_refreshes_refresh_id", "marketplace_refreshes", ["refresh_id"])
    if postgres:
        for table in ("listing_refreshes", "marketplace_refreshes"):
            _protect_table(bind, table)
        # Keep the installed worker's lease sweep, fairness ordering and grants intact.
        claim = bind.scalar(sa.text(
            "SELECT pg_get_functiondef('anteroom_private.claim_background_task(text)'::regprocedure)"
        ))
        allowed = "pending.kind IN ('generate', 'chat', 'assistant')"
        if allowed not in claim and "'floor_refresh'" not in claim:
            raise RuntimeError("Unexpected hosted background task claim function")
        op.execute(claim.replace(allowed, "pending.kind IN ('generate', 'chat', 'assistant', 'floor_refresh')"))

    with op.get_context().autocommit_block() if postgres else nullcontext():
        if postgres:
            valid = bind.scalar(
                sa.text("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"),
                {"name": INDEX_NAME},
            )
            if valid is True:
                return
            if valid is False:
                op.drop_index(INDEX_NAME, table_name="plan_usage_events", postgresql_concurrently=True)
        predicate = sa.text("reference_id IS NOT NULL AND kind IN ('ai_listing', 'comps_refresh', 'comps_refund')")
        op.create_index(
            INDEX_NAME, "plan_usage_events", ["user_id", "kind", "reference_id"],
            unique=True, sqlite_where=predicate, postgresql_where=predicate,
            postgresql_concurrently=True, if_not_exists=not postgres,
        )


def downgrade() -> None:
    # Historical migration tests traverse an unused head. Never discard
    # seller settings, task history or prepared work during that traversal.
    bind = op.get_bind()
    for table, condition in (
        ("listing_refreshes", "true"),
        ("marketplace_relist_rules", "refresh_enabled OR NOT replace_locked_copy OR max_refresh_cycles <> 1 "
                                     "OR max_regenerations_per_day <> 1"),
        ("relist_schedule_cadences", "preparation_daily_cap <> 10"),
        ("background_tasks", "kind = 'floor_refresh'"),
        ("marketplace_relist_logs", "candidate IS NOT NULL"),
    ):
        if bind.scalar(sa.text(f"SELECT 1 FROM {table} WHERE {condition} LIMIT 1")):
            raise RuntimeError("Listing refresh data is forward-only")
    if bind.dialect.name == "postgresql":
        claim = bind.scalar(sa.text(
            "SELECT pg_get_functiondef('anteroom_private.claim_background_task(text)'::regprocedure)"
        ))
        op.execute(claim.replace("pending.kind IN ('generate', 'chat', 'assistant', 'floor_refresh')",
                                 "pending.kind IN ('generate', 'chat', 'assistant')"))
    op.drop_index(INDEX_NAME, table_name="plan_usage_events")
    op.drop_table("marketplace_refreshes")
    op.drop_table("listing_refreshes")
    op.drop_column("relist_schedule_cadences", "preparation_daily_cap")
    for column in ("refresh_enabled", "replace_locked_copy", "max_refresh_cycles", "max_regenerations_per_day"):
        op.drop_column("marketplace_relist_rules", column)
    op.drop_column("marketplace_relist_logs", "candidate")
