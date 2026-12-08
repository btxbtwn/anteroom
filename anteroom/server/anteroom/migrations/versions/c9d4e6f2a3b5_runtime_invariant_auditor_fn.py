"""Add aggregate-only hosted runtime invariant auditor function in anteroom_private."""
import sqlalchemy as sa
from alembic import op

revision = "c9d4e6f2a3b5"
down_revision = "c9d4e2a8f1b0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute("""
        CREATE FUNCTION anteroom_private.audit_runtime_invariants(p_stale_cutoff timestamptz)
        RETURNS TABLE(
            orphaned_dispatched_jobs bigint,
            stuck_busy_listings bigint,
            stale_scheduled_drafts bigint,
            published_without_listing_id bigint,
            relist_cap_over_limit bigint
        )
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path='' AS $$
            SELECT
                (
                    SELECT count(*) FROM public.jobs
                    WHERE status IN ('dispatched', 'awaiting_extension')
                      AND leased_until IS NOT NULL
                      AND leased_until < p_stale_cutoff
                ) AS orphaned_dispatched_jobs,
                (
                    SELECT count(*) FROM public.marketplace_listings AS ml
                    WHERE ml.state IN ('saving', 'publishing', 'updating')
                      AND (
                          ml.job_id IS NULL
                          OR NOT EXISTS (
                              SELECT 1 FROM public.jobs AS j
                              WHERE j.id = ml.job_id
                                AND j.status IN ('queued', 'dispatched', 'awaiting_extension')
                          )
                      )
                ) AS stuck_busy_listings,
                (
                    SELECT count(*) FROM public.listings AS l
                    WHERE l.scheduled_status = 'scheduled'
                      AND (
                          l.scheduled_confirmed_at IS NULL
                          OR (
                              l.scheduled_revision_id IS NOT NULL
                              AND l.current_revision_id IS NOT NULL
                              AND l.scheduled_revision_id <> l.current_revision_id
                          )
                      )
                ) AS stale_scheduled_drafts,
                (
                    SELECT count(*) FROM public.marketplace_listings AS ml
                    WHERE ml.state = 'published'
                      AND (ml.listing_id IS NULL OR ml.listing_id = '')
                      AND (ml.listing_url IS NULL OR ml.listing_url = '')
                ) AS published_without_listing_id,
                (
                    SELECT count(*) FROM public.marketplace_relist_rules AS r
                    WHERE r.enabled IS TRUE
                      AND r.daily_cap > 100
                ) AS relist_cap_over_limit
        $$;
        REVOKE ALL ON FUNCTION anteroom_private.audit_runtime_invariants(timestamptz) FROM PUBLIC, anteroom_seller;
    """)
    if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname='anteroom_api'")):
        op.execute(
            "GRANT EXECUTE ON FUNCTION anteroom_private.audit_runtime_invariants(timestamptz) TO anteroom_api"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS anteroom_private.audit_runtime_invariants(timestamptz)")
