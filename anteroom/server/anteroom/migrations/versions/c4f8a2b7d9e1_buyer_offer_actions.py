"""Journal seller-confirmed accept, decline and counter actions on incoming offers.

Revision ID: c4f8a2b7d9e1
Revises: a7c3e9f1b2d4
Create Date: 2026-12-17 06:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "c4f8a2b7d9e1"
down_revision = "a7c3e9f1b2d4"
branch_labels = None
depends_on = None

LOCAL_OWNER = "00000000-0000-0000-0000-000000000000"
TABLE = "buyer_inbox_offer_actions"
OWNER = (
    "user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
    "AND user_id <> '00000000-0000-0000-0000-000000000000'"
)


def _enable_rls(bind) -> None:
    op.execute(f'ALTER TABLE public."{TABLE}" ENABLE ROW LEVEL SECURITY')
    op.execute(
        f'CREATE POLICY seller_owner ON public."{TABLE}" AS RESTRICTIVE FOR ALL TO PUBLIC '
        f"USING ({OWNER}) WITH CHECK ({OWNER})"
    )
    op.execute(
        f'CREATE POLICY seller_access ON public."{TABLE}" FOR ALL TO anteroom_seller '
        "USING (true) WITH CHECK (true)"
    )
    op.execute(f'REVOKE ALL ON TABLE public."{TABLE}" FROM PUBLIC')
    for role in ("anon", "authenticated", "service_role"):
        if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}):
            op.execute(f'REVOKE ALL ON TABLE public."{TABLE}" FROM {role}')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public."{TABLE}" TO anteroom_seller')
    op.execute(f'DROP TRIGGER IF EXISTS account_write_guard ON public."{TABLE}"')
    op.execute(
        f'CREATE TRIGGER account_write_guard BEFORE INSERT OR UPDATE ON public."{TABLE}" '
        "FOR EACH ROW EXECUTE FUNCTION anteroom_private.guard_account_write()"
    )


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE not in set(sa.inspect(bind).get_table_names()):
        op.create_table(
            "buyer_inbox_offer_actions",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("thread_id", sa.String(), nullable=False),
            sa.Column("message_id", sa.String(), nullable=False),
            sa.Column("marketplace", sa.String(16), nullable=False),
            sa.Column("listing_id", sa.String(256)),
            sa.Column("action", sa.String(8), nullable=False),
            sa.Column("offer_amount_cents", sa.Integer(), nullable=False),
            sa.Column("counter_amount_cents", sa.Integer()),
            sa.Column("currency", sa.String(3)),
            sa.Column("floor_cents", sa.Integer()),
            sa.Column("listing_price_cents", sa.Integer()),
            sa.Column("client_request_id", sa.String(64), nullable=False),
            sa.Column("status", sa.String(12), server_default="pending", nullable=False),
            sa.Column("error_class", sa.String(32)),
            sa.Column("external_receipt_id", sa.String(256)),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime()),
            sa.CheckConstraint("action IN ('accept', 'decline', 'counter')",
                               name="ck_buyer_inbox_offer_action_kind"),
            sa.CheckConstraint("status IN ('pending', 'sent', 'failed', 'unconfirmed')",
                               name="ck_buyer_inbox_offer_action_status"),
            sa.CheckConstraint("counter_amount_cents IS NULL OR counter_amount_cents > 0",
                               name="ck_buyer_inbox_offer_action_counter_amount"),
            sa.UniqueConstraint("user_id", "id", name="uq_buyer_inbox_offer_actions_seller_id"),
            sa.UniqueConstraint("user_id", "client_request_id",
                                name="uq_buyer_inbox_offer_actions_request"),
            sa.ForeignKeyConstraint(["user_id", "thread_id"],
                                    ["buyer_inbox_threads.user_id", "buyer_inbox_threads.id"],
                                    ondelete="CASCADE", name="fk_buyer_inbox_offer_actions_seller_thread",
                                    deferrable=True, initially="DEFERRED"),
        )
        op.create_index("ix_buyer_inbox_offer_actions_user_id", "buyer_inbox_offer_actions", ["user_id"])
        op.create_index("ix_buyer_inbox_offer_actions_thread", "buyer_inbox_offer_actions",
                        ["user_id", "thread_id", "created_at"])
        op.create_index("ix_buyer_inbox_offer_actions_message", "buyer_inbox_offer_actions",
                        ["user_id", "message_id", "created_at"])
    if bind.dialect.name == "postgresql":
        _enable_rls(bind)


def downgrade() -> None:
    op.drop_table(TABLE)
