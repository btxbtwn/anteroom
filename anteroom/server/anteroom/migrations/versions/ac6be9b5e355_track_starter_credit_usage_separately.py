"""Track starter credit usage separately.

Revision ID: ac6be9b5e355
Revises: 5d83c1a9f4e2
Create Date: 2026-12-01 00:56:25.197183
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = 'ac6be9b5e355'
down_revision = '5d83c1a9f4e2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Legacy adoption can create plan_usage_events at the current model shape.
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("plan_usage_events")}
    if "starter_credit" not in columns:
        # Existing debits and refunds belonged to monthly allowances.
        op.add_column(
            "plan_usage_events",
            sa.Column("starter_credit", sa.Boolean(), server_default=sa.false(), nullable=False),
        )

    if op.get_bind().dialect.name != "postgresql":
        return

    # Replace the operator-only report in place to keep its existing grants.
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.list_seller_plans(p_period text)
        RETURNS TABLE (
            user_id text,
            plan_id text,
            billing_interval text,
            assigned_by text,
            note text,
            created_at timestamptz,
            updated_at timestamptz,
            credits_used integer,
            listed_items_used integer
        )
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
            WITH credit_totals AS (
                SELECT pe.user_id,
                       SUM(pe.credits) FILTER (WHERE pe.starter_credit) AS starter_credits,
                       SUM(pe.credits) FILTER (WHERE NOT pe.starter_credit) AS monthly_credits
                FROM public.plan_usage_events AS pe
                WHERE pe.kind <> 'listed_item' AND (pe.period = p_period OR pe.starter_credit)
                GROUP BY pe.user_id
            ),
            item_totals AS (
                SELECT pe.user_id, COUNT(DISTINCT pe.conversation_id)::integer AS listed_items_used
                FROM public.plan_usage_events AS pe
                WHERE pe.period = p_period AND pe.kind = 'listed_item' AND pe.conversation_id IS NOT NULL
                GROUP BY pe.user_id
            ),
            owners AS (
                SELECT sp.user_id FROM public.seller_plans AS sp
                UNION SELECT ct.user_id FROM credit_totals AS ct
                UNION SELECT it.user_id FROM item_totals AS it
            )
            SELECT o.user_id::text,
                   COALESCE(sp.plan_id, 'free')::text,
                   COALESCE(sp.billing_interval, 'monthly')::text,
                   sp.assigned_by::text,
                   sp.note::text,
                   sp.created_at,
                   sp.updated_at,
                   GREATEST(0, CASE WHEN COALESCE(sp.plan_id, 'free') = 'free'
                                    THEN ct.starter_credits ELSE ct.monthly_credits END)::integer,
                   COALESCE(it.listed_items_used, 0)::integer
            FROM owners AS o
            LEFT JOIN public.seller_plans AS sp ON sp.user_id = o.user_id
            LEFT JOIN credit_totals AS ct ON ct.user_id = o.user_id
            LEFT JOIN item_totals AS it ON it.user_id = o.user_id
            ORDER BY o.user_id ASC;
        $$;
    """)


def downgrade() -> None:
    # Refuse before any DDL: dropping the flag would fold Starter debits into
    # monthly allowances.
    starter_events = op.get_bind().execute(
        sa.text("SELECT COUNT(*) FROM plan_usage_events WHERE starter_credit")
    ).scalar_one()
    if starter_events:
        raise RuntimeError("Downgrading would discard the starter credit accounting history")

    if op.get_bind().dialect.name == "postgresql":
        # Restore the previous report in place, keeping its grants.
        op.execute("""
            CREATE OR REPLACE FUNCTION anteroom_private.list_seller_plans(p_period text)
            RETURNS TABLE (
                user_id text,
                plan_id text,
                billing_interval text,
                assigned_by text,
                note text,
                created_at timestamptz,
                updated_at timestamptz,
                credits_used integer,
                listed_items_used integer
            )
            LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
                WITH owners AS (
                    SELECT sp.user_id FROM public.seller_plans AS sp
                    UNION
                    SELECT DISTINCT pe.user_id FROM public.plan_usage_events AS pe WHERE pe.period = p_period
                ),
                credit_totals AS (
                    SELECT pe.user_id, GREATEST(0, COALESCE(SUM(pe.credits), 0))::integer AS credits_used
                    FROM public.plan_usage_events AS pe
                    WHERE pe.period = p_period AND pe.kind <> 'listed_item'
                    GROUP BY pe.user_id
                ),
                item_totals AS (
                    SELECT pe.user_id, COUNT(DISTINCT pe.conversation_id)::integer AS listed_items_used
                    FROM public.plan_usage_events AS pe
                    WHERE pe.period = p_period AND pe.kind = 'listed_item' AND pe.conversation_id IS NOT NULL
                    GROUP BY pe.user_id
                )
                SELECT o.user_id::text,
                       COALESCE(sp.plan_id, 'free')::text,
                       COALESCE(sp.billing_interval, 'monthly')::text,
                       sp.assigned_by::text,
                       sp.note::text,
                       sp.created_at,
                       sp.updated_at,
                       COALESCE(ct.credits_used, 0)::integer,
                       COALESCE(it.listed_items_used, 0)::integer
                FROM owners AS o
                LEFT JOIN public.seller_plans AS sp ON sp.user_id = o.user_id
                LEFT JOIN credit_totals AS ct ON ct.user_id = o.user_id
                LEFT JOIN item_totals AS it ON it.user_id = o.user_id
                ORDER BY o.user_id ASC;
            $$;
        """)
    with op.batch_alter_table("plan_usage_events", schema=None) as batch_op:
        batch_op.drop_column("starter_credit")
