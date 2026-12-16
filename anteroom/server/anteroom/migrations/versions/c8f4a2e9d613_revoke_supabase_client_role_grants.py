"""Revoke Supabase client roles from hosted application tables.

Revision ID: c8f4a2e9d613
Revises: 8f2c4a7d91e6
Create Date: 2026-12-16 00:00:00.000000

Supabase's security advisor found default ``anon`` and ``authenticated`` grants
(including TRUNCATE) still present on hosted ``public`` tables. Row security
blocks their rows today, but TRUNCATE is not governed by RLS. This revision
revokes direct grants on every Anteroom application table and sequence, plus
the migration metadata table, so only ``anteroom_api``, ``anteroom_seller``,
and the migration owner hold privileges.

``authenticated`` keeps SELECT on ``seller_changes`` for Supabase Realtime
Postgres Changes until the installed iPhone app moves fully to Broadcast
(target 2026-12-20, revision 26c67b32452c). Supabase's ``auth``, ``storage``,
``realtime``, and ``vault`` schemas are intentionally untouched.

The revision also removes inherited default privileges for tables and sequences
created by this migration role in ``public``. It is idempotent and safe on both
an existing database and a fresh migration run.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "c8f4a2e9d613"
down_revision = "8f2c4a7d91e6"
branch_labels = None
depends_on = None

# Public tables created by Anteroom migrations. Auth, Storage, Realtime and
# Vault live in their own schemas and are never touched.
APPLICATION_TABLES = (
    "ad_spend",
    "api_usage_events",
    "assistant_memories",
    "assistant_messages",
    "assistant_threads",
    "attention_dismissals",
    "automation_applications",
    "automation_approvals",
    "automation_relist_gaps",
    "automation_runs",
    "automations",
    "background_task_events",
    "background_tasks",
    "bundle_components",
    "business_expenses",
    "category_field_schemas",
    "category_nodes",
    "category_schemas",
    "category_tree_nodes",
    "category_trees",
    "cloud_marketplace_sessions",
    "cloud_operation_journals",
    "cloud_session_audit",
    "conversations",
    "diagnostic_runs",
    "draft_schedule_cadences",
    "ebay_actions",
    "ebay_offer_attempts",
    "ebay_offer_policies",
    "ebay_offer_rules",
    "error_email_groups",
    "error_email_occurrences",
    "error_email_state",
    "field_observations",
    "field_registry",
    "fill_log_entries",
    "generation_timings",
    "import_reviews",
    "item_price_baselines",
    "job_events",
    "jobs",
    "listing_copy_receipts",
    "listing_corrections",
    "listing_promotions",
    "listing_quality_attempts",
    "listing_revisions",
    "listing_templates",
    "listing_videos",
    "listings",
    "marketplace_connections",
    "marketplace_listing_history",
    "marketplace_listings",
    "marketplace_offer_floors",
    "marketplace_relist_logs",
    "marketplace_relist_rules",
    "marketplace_relist_schedules",
    "marketplace_sales",
    "marketplace_sign_ins",
    "mcp_access_tokens",
    "mcp_feedback",
    "mcp_oauth_connections",
    "mcp_photo_uploads",
    "messages",
    "photo_fingerprints",
    "photos",
    "plaid_connections",
    "plaid_transactions",
    "plan_usage_events",
    "promotion_automations",
    "promotion_runs",
    "relist_schedule_cadences",
    "sale_events",
    "sale_returns",
    "sale_snapshots",
    "sale_sync_events",
    "scheduled_publish_logs",
    "seller_changes",
    "seller_email_deliveries",
    "seller_email_preferences",
    "seller_goals",
    "seller_plans",
    "similar_item_reviews",
    "source_boxes",
    "sourcing_lots",
    "stock_locations",
    "user_preferences",
    "user_secret_references",
    "vendoo_draft_cache",
)
APPLICATION_TABLE_SET = frozenset(APPLICATION_TABLES)
MIGRATION_TABLES = ("alembic_version",)
CLIENT_ROLES = ("anon", "authenticated")
REALTIME_READ_TABLE = "seller_changes"


def _existing_roles(bind) -> list[str]:
    return [
        role for role in CLIENT_ROLES
        if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role})
    ]


def _targets(bind) -> tuple[set[str], list[str], list[str]]:
    public_tables = set(sa.inspect(bind).get_table_names(schema="public"))
    tables = [
        table for table in (*APPLICATION_TABLES, *MIGRATION_TABLES)
        if table in public_tables
    ]
    sequences = sorted(
        sequence
        for sequence, owner_table in bind.execute(sa.text("""
            SELECT DISTINCT seq.relname, tbl.relname
            FROM pg_class AS seq
            JOIN pg_namespace AS seq_ns ON seq_ns.oid = seq.relnamespace
            JOIN pg_depend AS dep ON dep.objid = seq.oid
                AND dep.classid = 'pg_class'::regclass
                AND dep.refclassid = 'pg_class'::regclass
                AND dep.deptype IN ('a', 'i')
            JOIN pg_class AS tbl ON tbl.oid = dep.refobjid
            JOIN pg_namespace AS tbl_ns ON tbl_ns.oid = tbl.relnamespace
            WHERE seq_ns.nspname = 'public' AND tbl_ns.nspname = 'public'
              AND seq.relkind = 'S'
        """)).all()
        if owner_table in APPLICATION_TABLE_SET
    )
    return public_tables, tables, sequences


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    roles = _existing_roles(bind)
    public_tables, tables, sequences = _targets(bind)

    # Each REVOKE takes a table lock. Autocommit keeps each one short instead
    # of holding every table lock until the whole revision commits. Every
    # statement is idempotent, so a deploy that stops part way can rerun safely.
    with op.get_context().autocommit_block():
        for table in tables:
            quoted = bind.dialect.identifier_preparer.quote(table)
            op.execute(f"REVOKE ALL PRIVILEGES ON TABLE public.{quoted} FROM PUBLIC")
            for role in roles:
                op.execute(f"REVOKE ALL PRIVILEGES ON TABLE public.{quoted} FROM {role}")
        for sequence in sequences:
            quoted = bind.dialect.identifier_preparer.quote(sequence)
            op.execute(f"REVOKE ALL PRIVILEGES ON SEQUENCE public.{quoted} FROM PUBLIC")
            for role in roles:
                op.execute(f"REVOKE ALL PRIVILEGES ON SEQUENCE public.{quoted} FROM {role}")

        # Postgres Changes still reads the seller's own change feed as the
        # signed-in browser/phone role; Broadcast does not need a table grant.
        if "authenticated" in roles and REALTIME_READ_TABLE in public_tables:
            op.execute(f"GRANT SELECT ON TABLE public.{REALTIME_READ_TABLE} TO authenticated")

        # Future tables/sequences created by the migration role in public must
        # not inherit Supabase's broad client-role defaults. Schemas used by
        # Auth, Storage, Realtime and Vault are outside this schema.
        grantees = ", ".join(("PUBLIC", *roles))
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM {grantees}")
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM {grantees}")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    roles = _existing_roles(bind)
    if not roles:
        return
    _, tables, sequences = _targets(bind)
    # Hosted deploys never downgrade, but local revision rollback restores the
    # broad client grants this revision removed.
    with op.get_context().autocommit_block():
        for table in tables:
            quoted = bind.dialect.identifier_preparer.quote(table)
            for role in roles:
                op.execute(f"GRANT ALL PRIVILEGES ON TABLE public.{quoted} TO {role}")
        for sequence in sequences:
            quoted = bind.dialect.identifier_preparer.quote(sequence)
            for role in roles:
                op.execute(f"GRANT ALL PRIVILEGES ON SEQUENCE public.{quoted} TO {role}")
        grantees = ", ".join(roles)
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO {grantees}")
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO {grantees}")
