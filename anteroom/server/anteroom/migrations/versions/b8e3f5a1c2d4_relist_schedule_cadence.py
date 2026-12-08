"""Auto-Relist daily cadence settings and scheduled relist slots.

Adds ``relist_schedule_cadences`` and ``marketplace_relist_schedules``
(seller-owned, RLS-protected on PostgreSQL) so sellers can spread unattended
Poshmark, Mercari, and Depop relists evenly across a daytime cadence window
and see upcoming scheduled slots. Updates ``anteroom_private.due_automation_owners()``
so hosted workers wake as soon as a scheduled relist slot becomes due (#2795).

Revision ID: b8e3f5a1c2d4
Revises: 4d2f8a6c1e93
Create Date: 2026-12-07 18:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = 'b8e3f5a1c2d4'
down_revision = '4d2f8a6c1e93'
branch_labels = None
depends_on = None

OWNER = ("user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
         "AND user_id <> '00000000-0000-0000-0000-000000000000'")

_RELIST_INTERVAL_SQL = """
    CASE
        WHEN rule.marketplace = 'ebay' THEN make_interval(
            mins => LEAST(30, GREATEST(2, COALESCE(rule.ebay_recreate_before_gtc_minutes, 30) / 2))
        )
        ELSE interval '30 minutes'
    END
"""


def _set_due_owners(bind, *, include_relist_schedules: bool) -> None:
    schedule_union = """
        UNION
        SELECT sched.user_id::text FROM public.marketplace_relist_schedules AS sched
            JOIN public.marketplace_relist_rules AS rule
                ON rule.user_id = sched.user_id AND rule.marketplace = sched.marketplace
            JOIN public.relist_schedule_cadences AS cadence
                ON cadence.user_id = sched.user_id
            WHERE cadence.enabled
                AND rule.enabled
                AND sched.status = 'scheduled'
                AND sched.scheduled_for <= (now() AT TIME ZONE 'utc')
                AND (
                    rule.last_run_at IS NULL
                    OR rule.last_run_at < sched.scheduled_for
                    OR rule.last_run_at <= (now() AT TIME ZONE 'utc') - interval '30 minutes'
                )
    """ if include_relist_schedules else ""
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
                AND (rule.last_run_at IS NULL OR rule.last_run_at <= (now() AT TIME ZONE 'utc') - ({_RELIST_INTERVAL_SQL}))
        {schedule_union}
        $$;
        REVOKE ALL ON FUNCTION anteroom_private.due_automation_owners() FROM PUBLIC, anteroom_seller;
    """)
    if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname='anteroom_api'")):
        op.execute('GRANT EXECUTE ON FUNCTION anteroom_private.due_automation_owners() TO anteroom_api')


def _protect_table(bind, table: str) -> None:
    op.execute(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'REVOKE ALL ON public."{table}" FROM PUBLIC')
    for role in ('anon', 'authenticated'):
        if bind.scalar(sa.text('SELECT 1 FROM pg_roles WHERE rolname=:role'), {'role': role}):
            op.execute(f'REVOKE ALL ON public."{table}" FROM {role}')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON public."{table}" TO anteroom_seller')
    op.execute(
        f'CREATE POLICY seller_owner ON public."{table}" AS RESTRICTIVE FOR ALL TO PUBLIC '
        f'USING ({OWNER}) WITH CHECK ({OWNER})'
    )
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
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if 'relist_schedule_cadences' not in tables:
        op.create_table(
            'relist_schedule_cadences',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('user_id', sa.String(36), nullable=False, server_default='00000000-0000-0000-0000-000000000000'),
            sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column('window_start', sa.String(5), nullable=False, server_default='09:00'),
            sa.Column('window_end', sa.String(5), nullable=False, server_default='17:00'),
            sa.Column('weekdays', sa.JSON(), nullable=False),
            sa.Column('timezone', sa.String(64), nullable=False, server_default='UTC'),
            sa.Column('start_next_day', sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('user_id', name='uq_relist_schedule_cadences_seller'),
        )
        op.create_index('ix_relist_schedule_cadences_user_id', 'relist_schedule_cadences', ['user_id'])

    if 'marketplace_relist_schedules' not in tables:
        op.create_table(
            'marketplace_relist_schedules',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('user_id', sa.String(36), nullable=False, server_default='00000000-0000-0000-0000-000000000000'),
            sa.Column('conversation_id', sa.String(), nullable=False),
            sa.Column('marketplace', sa.String(32), nullable=False),
            sa.Column('listing_id', sa.String(), nullable=True),
            sa.Column('scheduled_for', sa.DateTime(), nullable=False),
            sa.Column('queue_position', sa.Integer(), nullable=True),
            sa.Column('status', sa.String(32), nullable=False, server_default='scheduled'),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint('id'),
            sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(
                ['user_id', 'conversation_id'],
                ['conversations.user_id', 'conversations.id'],
                name='fk_marketplace_relist_schedules_seller_conversation_id',
                deferrable=True,
                initially='DEFERRED',
            ),
            sa.UniqueConstraint(
                'user_id',
                'conversation_id',
                'marketplace',
                name='uq_marketplace_relist_schedules_item',
            ),
        )
        op.create_index('ix_marketplace_relist_schedules_user_id', 'marketplace_relist_schedules', ['user_id'])
        op.create_index('ix_marketplace_relist_schedules_conversation_id', 'marketplace_relist_schedules', ['conversation_id'])
        op.create_index(
            'ix_marketplace_relist_schedules_owner_due',
            'marketplace_relist_schedules',
            ['user_id', 'status', 'scheduled_for'],
        )

    if bind.dialect.name != 'postgresql':
        return

    for table in ('relist_schedule_cadences', 'marketplace_relist_schedules'):
        _protect_table(bind, table)
    _set_due_owners(bind, include_relist_schedules=True)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        _set_due_owners(bind, include_relist_schedules=False)
        for table in ('marketplace_relist_schedules', 'relist_schedule_cadences'):
            op.execute(f'DROP TRIGGER IF EXISTS account_write_guard ON public."{table}"')

    inspector = sa.inspect(bind)
    if inspector.has_table('marketplace_relist_schedules'):
        op.drop_table('marketplace_relist_schedules')
    if inspector.has_table('relist_schedule_cadences'):
        op.drop_table('relist_schedule_cadences')
