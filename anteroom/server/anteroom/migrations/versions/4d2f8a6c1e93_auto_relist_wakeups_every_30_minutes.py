"""Wake idle Auto-Relist owners every 30 minutes instead of every 5.

``anteroom_private.due_automation_owners()`` lists a seller whose enabled relist
rule has not run for ``AUTO_RELIST_TICK_INTERVAL``. Auto-relist acts on listings
that went stale over days and under a daily cap, so a pass every 30 minutes
loses nothing while reading the catalog six times less often (#2780).

Revision ID: 4d2f8a6c1e93
Revises: ac6be9b5e355
Create Date: 2026-12-06 12:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '4d2f8a6c1e93'
down_revision = 'ac6be9b5e355'
branch_labels = None
depends_on = None


def _set_due_owners(bind, relist_interval_sql: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION anteroom_private.due_automation_owners()
        RETURNS TABLE(owner_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path='' AS $$
        SELECT automation.user_id::text FROM public.automations AS automation
            WHERE automation.status = 'active' AND automation.next_run_at <= (now() AT TIME ZONE 'utc')
        UNION
        SELECT run.user_id::text FROM public.automation_runs AS run
            WHERE run.status IN ('running', 'waiting')
        UNION
        SELECT listing.user_id::text FROM public.listings AS listing
            WHERE (
                listing.ready_to_list AND listing.scheduled_status = 'scheduled'
                AND listing.scheduled_confirmed_at IS NOT NULL
                AND listing.scheduled_publish_at <= (now() AT TIME ZONE 'utc')
            ) OR (
                listing.scheduled_status = 'publishing'
                AND listing.updated_at IS NOT NULL
                AND listing.updated_at <= (now() AT TIME ZONE 'utc') - interval '15 minutes'
            )
        UNION
        SELECT rule.user_id::text FROM public.marketplace_relist_rules AS rule
            WHERE rule.enabled
                AND (rule.last_run_at IS NULL OR rule.last_run_at <= (now() AT TIME ZONE 'utc') - ({relist_interval_sql}))
        $$;
        REVOKE ALL ON FUNCTION anteroom_private.due_automation_owners() FROM PUBLIC, anteroom_seller;
    """)
    if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname='anteroom_api'")):
        op.execute('GRANT EXECUTE ON FUNCTION anteroom_private.due_automation_owners() TO anteroom_api')


_UPGRADE_RELIST_INTERVAL_SQL = """
    CASE
        WHEN rule.marketplace = 'ebay' THEN make_interval(
            mins => LEAST(30, GREATEST(2, COALESCE(rule.ebay_recreate_before_gtc_minutes, 30) / 2))
        )
        ELSE interval '30 minutes'
    END
"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        _set_due_owners(bind, _UPGRADE_RELIST_INTERVAL_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        _set_due_owners(bind, "interval '5 minutes'")
