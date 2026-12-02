"""Announce newly queued tasks so an idle draft worker stops polling for them

Postgres sends ``pg_notify('anteroom_task_queued', '')`` when a queued task is
inserted, on commit of the writing transaction; see services/task_signals.py.

Revision ID: b7d40e2a95c1
Revises: 5d83c1a9f4e2
Create Date: 2026-12-01 12:00:00.000000
"""
from __future__ import annotations

from alembic import op


revision = 'b7d40e2a95c1'
down_revision = '5d83c1a9f4e2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != 'postgresql':
        return  # The Mac's SQLite has one process, which wakes its own worker.
    op.execute("""
        CREATE SCHEMA IF NOT EXISTS anteroom_private;
        CREATE OR REPLACE FUNCTION anteroom_private.announce_queued_task()
        RETURNS trigger LANGUAGE plpgsql SET search_path='' AS $$
        BEGIN
            -- The worker claims through the queue, so the notice names nothing.
            -- Identical notices in one transaction arrive once.
            PERFORM pg_notify('anteroom_task_queued', '');
            RETURN NULL;
        END $$;
        REVOKE ALL ON FUNCTION anteroom_private.announce_queued_task() FROM PUBLIC;
        DROP TRIGGER IF EXISTS announce_queued_task ON public.background_tasks;
        CREATE TRIGGER announce_queued_task AFTER INSERT ON public.background_tasks
            FOR EACH ROW WHEN (NEW.status = 'queued')
            EXECUTE FUNCTION anteroom_private.announce_queued_task();
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != 'postgresql':
        return
    op.execute("""
        DROP TRIGGER IF EXISTS announce_queued_task ON public.background_tasks;
        DROP FUNCTION IF EXISTS anteroom_private.announce_queued_task();
    """)
