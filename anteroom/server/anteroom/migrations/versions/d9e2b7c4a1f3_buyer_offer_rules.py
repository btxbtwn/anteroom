"""Add opt-in incoming-offer rules, their decision log and pending approval cards.

Revision ID: d9e2b7c4a1f3
Revises: c4f8a2b7d9e1
Create Date: 2026-12-17 07:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "d9e2b7c4a1f3"
down_revision = "c4f8a2b7d9e1"
branch_labels = None
depends_on = None

LOCAL_OWNER = "00000000-0000-0000-0000-000000000000"
OWNER = (
    "user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
    "AND user_id <> '00000000-0000-0000-0000-000000000000'"
)


def _enable_rls(bind, table: str) -> None:
    op.execute(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY')
    op.execute(
        f'CREATE POLICY seller_owner ON public."{table}" AS RESTRICTIVE FOR ALL TO PUBLIC '
        f"USING ({OWNER}) WITH CHECK ({OWNER})"
    )
    op.execute(
        f'CREATE POLICY seller_access ON public."{table}" FOR ALL TO anteroom_seller '
        "USING (true) WITH CHECK (true)"
    )
    op.execute(f'REVOKE ALL ON TABLE public."{table}" FROM PUBLIC')
    for role in ("anon", "authenticated", "service_role"):
        if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}):
            op.execute(f'REVOKE ALL ON TABLE public."{table}" FROM {role}')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public."{table}" TO anteroom_seller')
    op.execute(f'DROP TRIGGER IF EXISTS account_write_guard ON public."{table}"')
    op.execute(
        f'CREATE TRIGGER account_write_guard BEFORE INSERT OR UPDATE ON public."{table}" '
        "FOR EACH ROW EXECUTE FUNCTION anteroom_private.guard_account_write()"
    )


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "buyer_offer_rules" not in tables:
        op.create_table(
            "buyer_offer_rules",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("marketplace", sa.String(16), nullable=False),
            sa.Column("enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
            sa.Column("floor_cents", sa.Integer()),
            sa.Column("counter_band_min_cents", sa.Integer(), nullable=False),
            sa.Column("counter_band_max_cents", sa.Integer(), nullable=False),
            sa.Column("below_band_action", sa.String(16), server_default="decline", nullable=False),
            sa.Column("confirmed_at", sa.DateTime()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("marketplace IN ('ebay', 'poshmark', 'mercari', 'depop')",
                               name="ck_buyer_offer_rule_marketplace"),
            sa.CheckConstraint("below_band_action IN ('decline', 'leave_unanswered')",
                               name="ck_buyer_offer_rule_below_action"),
            sa.CheckConstraint("floor_cents IS NULL OR floor_cents > 0",
                               name="ck_buyer_offer_rule_floor"),
            sa.CheckConstraint("counter_band_min_cents > 0",
                               name="ck_buyer_offer_rule_band_min"),
            sa.CheckConstraint("counter_band_max_cents >= counter_band_min_cents",
                               name="ck_buyer_offer_rule_band_order"),
            sa.UniqueConstraint("user_id", "marketplace", name="uq_buyer_offer_rules_marketplace"),
            sa.UniqueConstraint("user_id", "id", name="uq_buyer_offer_rules_seller_id"),
        )
        op.create_index("ix_buyer_offer_rules_user_id", "buyer_offer_rules", ["user_id"])
    if "buyer_offer_rule_decisions" not in tables:
        op.create_table(
            "buyer_offer_rule_decisions",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("rule_id", sa.String(), nullable=False),
            sa.Column("thread_id", sa.String(), nullable=False),
            sa.Column("message_id", sa.String(), nullable=False),
            sa.Column("marketplace", sa.String(16), nullable=False),
            sa.Column("listing_id", sa.String(256)),
            sa.Column("offer_amount_cents", sa.Integer(), nullable=False),
            sa.Column("counter_amount_cents", sa.Integer()),
            sa.Column("floor_cents", sa.Integer()),
            sa.Column("listing_price_cents", sa.Integer()),
            sa.Column("currency", sa.String(3)),
            sa.Column("recommendation", sa.String(20), nullable=False),
            sa.Column("reason", sa.String(64), nullable=False),
            sa.Column("detail", sa.String(240)),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint(
                "recommendation IN ('accept', 'counter', 'decline', 'leave_unanswered', 'none')",
                name="ck_buyer_offer_rule_decision_recommendation",
            ),
            sa.CheckConstraint("counter_amount_cents IS NULL OR counter_amount_cents > 0",
                               name="ck_buyer_offer_rule_decision_counter_amount"),
            sa.UniqueConstraint("user_id", "message_id", name="uq_buyer_offer_rule_decisions_message"),
            sa.UniqueConstraint("user_id", "id", name="uq_buyer_offer_rule_decisions_seller_id"),
            sa.ForeignKeyConstraint(["user_id", "rule_id"],
                                    ["buyer_offer_rules.user_id", "buyer_offer_rules.id"],
                                    ondelete="CASCADE", name="fk_buyer_offer_rule_decisions_rule",
                                    deferrable=True, initially="DEFERRED"),
            sa.ForeignKeyConstraint(["user_id", "thread_id"],
                                    ["buyer_inbox_threads.user_id", "buyer_inbox_threads.id"],
                                    ondelete="CASCADE", name="fk_buyer_offer_rule_decisions_thread",
                                    deferrable=True, initially="DEFERRED"),
        )
        op.create_index("ix_buyer_offer_rule_decisions_user_id", "buyer_offer_rule_decisions", ["user_id"])
        op.create_index("ix_buyer_offer_rule_decisions_thread", "buyer_offer_rule_decisions",
                        ["user_id", "thread_id", "created_at"])
    if "buyer_offer_approvals" not in tables:
        op.create_table(
            "buyer_offer_approvals",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("rule_id", sa.String(), nullable=False),
            sa.Column("decision_id", sa.String(), nullable=False),
            sa.Column("thread_id", sa.String(), nullable=False),
            sa.Column("message_id", sa.String(), nullable=False),
            sa.Column("marketplace", sa.String(16), nullable=False),
            sa.Column("listing_id", sa.String(256)),
            sa.Column("conversation_id", sa.String()),
            sa.Column("title", sa.String(500)),
            sa.Column("action", sa.String(10), nullable=False),
            sa.Column("offer_amount_cents", sa.Integer(), nullable=False),
            sa.Column("counter_amount_cents", sa.Integer()),
            sa.Column("floor_cents", sa.Integer()),
            sa.Column("listing_price_cents", sa.Integer()),
            sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
            sa.Column("reason", sa.String(64), nullable=False),
            sa.Column("detail", sa.String(240)),
            sa.Column("status", sa.String(12), server_default="pending", nullable=False),
            sa.Column("action_id", sa.String()),
            sa.Column("decided_at", sa.DateTime()),
            sa.Column("decided_by", sa.String(120)),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("action IN ('accept', 'decline', 'counter')",
                               name="ck_buyer_offer_approval_action"),
            sa.CheckConstraint("status IN ('pending', 'approved', 'dismissed')",
                               name="ck_buyer_offer_approval_status"),
            sa.CheckConstraint("counter_amount_cents IS NULL OR counter_amount_cents > 0",
                               name="ck_buyer_offer_approval_counter_amount"),
            sa.UniqueConstraint("user_id", "message_id", name="uq_buyer_offer_approvals_message"),
            sa.UniqueConstraint("user_id", "id", name="uq_buyer_offer_approvals_seller_id"),
            sa.ForeignKeyConstraint(["user_id", "rule_id"],
                                    ["buyer_offer_rules.user_id", "buyer_offer_rules.id"],
                                    ondelete="CASCADE", name="fk_buyer_offer_approvals_rule",
                                    deferrable=True, initially="DEFERRED"),
            sa.ForeignKeyConstraint(["user_id", "decision_id"],
                                    ["buyer_offer_rule_decisions.user_id", "buyer_offer_rule_decisions.id"],
                                    ondelete="CASCADE", name="fk_buyer_offer_approvals_decision",
                                    deferrable=True, initially="DEFERRED"),
            sa.ForeignKeyConstraint(["user_id", "thread_id"],
                                    ["buyer_inbox_threads.user_id", "buyer_inbox_threads.id"],
                                    ondelete="CASCADE", name="fk_buyer_offer_approvals_thread",
                                    deferrable=True, initially="DEFERRED"),
        )
        op.create_index("ix_buyer_offer_approvals_user_id", "buyer_offer_approvals", ["user_id"])
        op.create_index("ix_buyer_offer_approvals_status", "buyer_offer_approvals",
                        ["user_id", "status", "created_at"])
        op.create_index("ix_buyer_offer_approvals_thread", "buyer_offer_approvals",
                        ["user_id", "thread_id", "created_at"])
    if bind.dialect.name == "postgresql":
        for table in ("buyer_offer_rules", "buyer_offer_rule_decisions", "buyer_offer_approvals"):
            _enable_rls(bind, table)


def downgrade() -> None:
    op.drop_table("buyer_offer_approvals")
    op.drop_table("buyer_offer_rule_decisions")
    op.drop_table("buyer_offer_rules")
