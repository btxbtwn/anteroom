"""announce_swept_background_tasks

A running background task no longer announces `listings` on each intermediate
save; it announces once when it finishes (#2651). A task whose worker died
never finishes, so the claim sweep that settles it announces for its seller.

Revision ID: b4e2d9c71a05
Revises: c7a9d3e14b08
Create Date: 2026-12-03 12:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = 'b4e2d9c71a05'
down_revision = 'c7a9d3e14b08'
branch_labels = None
depends_on = None


def _claim_function(sweep: str) -> str:
    return """
        CREATE OR REPLACE FUNCTION anteroom_private.claim_background_task(worker_token text)
        RETURNS TABLE(task_id text, owner_id text) LANGUAGE plpgsql SECURITY DEFINER SET search_path='' AS $$
        BEGIN
            IF worker_token IS NULL OR worker_token !~ '^[0-9a-f-]{36}$' THEN
                RAISE invalid_parameter_value USING MESSAGE='Invalid worker lease';
            END IF;
            -- An expired generation may have saved a partial revision. Never
            -- replay automatically and overwrite edits made since that save.
            """ + sweep + """
            RETURN QUERY
                UPDATE public.background_tasks AS task SET status='running', lease_token=worker_token,
                    leased_until=now() + interval '2 minutes', updated_at=now()
                WHERE task.id = (
                    SELECT pending.id FROM public.background_tasks AS pending
                    WHERE pending.status='queued' AND pending.kind IN ('generate', 'chat', 'assistant')
                    AND pending.user_id <> '00000000-0000-0000-0000-000000000000'
                    ORDER BY
                        -- After a minute, aged work outranks fresh interactive tasks so
                        -- continuous chat cannot starve old generations, while still
                        -- balancing fairly across sellers by fewest running tasks.
                        CASE
                            WHEN pending.created_at <= now() - interval '1 minute' THEN 0
                            WHEN pending.kind IN ('assistant', 'chat') THEN 1
                            ELSE 2
                        END,
                        (
                            SELECT count(*) FROM public.background_tasks AS active
                            WHERE active.user_id = pending.user_id
                              AND active.status = 'running'
                              AND active.leased_until >= now()
                        ),
                        pending.created_at,
                        pending.id
                    FOR UPDATE SKIP LOCKED LIMIT 1
                ) RETURNING task.id::text, task.user_id::text;
        END $$;
        REVOKE ALL ON FUNCTION anteroom_private.claim_background_task(text) FROM PUBLIC, anteroom_seller;
    """


_EXPIRE = """
                UPDATE public.background_tasks SET status='failed', lease_token=NULL,
                    error=CASE WHEN kind='assistant'
                        THEN 'This answer was interrupted before it finished. Nothing from it was saved. Retry to ask again.'
                        ELSE 'This task was interrupted. Review the saved draft before retrying.' END,
                    updated_at=now()
                    WHERE status='running' AND leased_until < now()
                    RETURNING conversation_id, user_id
"""

# Its intermediate saves stayed quiet, and the draft leaves `in_progress`:
# announce `listings` once for each seller whose task this settles.
_ANNOUNCING_SWEEP = """WITH expired AS (""" + _EXPIRE + """
            ), released AS (
                UPDATE public.conversations AS conversation SET status='draft'
                FROM expired WHERE conversation.id=expired.conversation_id
                AND conversation.user_id=expired.user_id AND conversation.status='in_progress'
            ) INSERT INTO public.seller_changes AS change (user_id, topic, changed_at)
                SELECT DISTINCT expired.user_id, 'listings', now() FROM expired
                WHERE expired.conversation_id IS NOT NULL
                ORDER BY expired.user_id
                ON CONFLICT (user_id, topic) DO UPDATE SET changed_at=excluded.changed_at;
"""

_PREVIOUS_SWEEP = """WITH expired AS (""" + _EXPIRE + """
            ) UPDATE public.conversations AS conversation SET status='draft'
                FROM expired WHERE conversation.id=expired.conversation_id
                AND conversation.user_id=expired.user_id AND conversation.status='in_progress';
"""


def _replace(sweep: str) -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    op.execute(_claim_function(sweep))
    if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname='anteroom_api'")):
        op.execute('GRANT EXECUTE ON FUNCTION anteroom_private.claim_background_task(text) TO anteroom_api')


def upgrade() -> None:
    _replace(_ANNOUNCING_SWEEP)


def downgrade() -> None:
    _replace(_PREVIOUS_SWEEP)
