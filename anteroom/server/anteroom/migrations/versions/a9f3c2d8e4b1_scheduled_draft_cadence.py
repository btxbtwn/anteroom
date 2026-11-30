"""Scheduled draft publishing cadence settings and per-draft queue mode.

Adds ``listings.scheduled_mode`` and ``listings.scheduled_queue_position`` so a
seller can either pin a draft to a specific publish time or add it to a daily
cadence that fills slots automatically and reflows when drafts change. Adds
``draft_schedule_cadences`` (seller-owned, RLS-protected on PostgreSQL).

Revision ID: a9f3c2d8e4b1
Revises: 3f2d884af901
Create Date: 2026-11-30 05:45:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = 'a9f3c2d8e4b1'
down_revision = '3f2d884af901'
branch_labels = None
depends_on = None

OWNER = ("user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
         "AND user_id <> '00000000-0000-0000-0000-000000000000'")


def _add_column_if_missing(inspector, table_name: str, column: sa.Column) -> None:
    if not inspector.has_table(table_name):
        return
    existing = {col['name'] for col in inspector.get_columns(table_name)}
    if column.name not in existing:
        op.add_column(table_name, column)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    _add_column_if_missing(inspector, 'listings', sa.Column('scheduled_mode', sa.String(16), nullable=True))
    _add_column_if_missing(inspector, 'listings', sa.Column('scheduled_queue_position', sa.Integer(), nullable=True))

    if 'draft_schedule_cadences' not in tables:
        op.create_table(
            'draft_schedule_cadences',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('user_id', sa.String(36), nullable=False, server_default='00000000-0000-0000-0000-000000000000'),
            sa.Column('daily_limit', sa.Integer(), nullable=False, server_default='5'),
            sa.Column('window_start', sa.String(5), nullable=False, server_default='09:00'),
            sa.Column('window_end', sa.String(5), nullable=False, server_default='17:00'),
            sa.Column('weekdays', sa.JSON(), nullable=False),
            sa.Column('timezone', sa.String(64), nullable=False, server_default='UTC'),
            sa.Column('start_next_day', sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('user_id', name='uq_draft_schedule_cadences_seller'),
        )
        op.create_index('ix_draft_schedule_cadences_user_id', 'draft_schedule_cadences', ['user_id'])

    if bind.dialect.name != 'postgresql':
        return

    table = 'draft_schedule_cadences'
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


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        op.execute('DROP TRIGGER IF EXISTS account_write_guard ON public."draft_schedule_cadences"')

    inspector = sa.inspect(bind)
    if inspector.has_table('draft_schedule_cadences'):
        op.drop_table('draft_schedule_cadences')

    if inspector.has_table('listings'):
        existing = {col['name'] for col in inspector.get_columns('listings')}
        with op.batch_alter_table('listings') as batch_op:
            if 'scheduled_queue_position' in existing:
                batch_op.drop_column('scheduled_queue_position')
            if 'scheduled_mode' in existing:
                batch_op.drop_column('scheduled_mode')
