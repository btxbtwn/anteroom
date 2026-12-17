"""Seller-scoped buyer inbox threads, messages, replies and source state.

Revision ID: a7c3e9f1b2d4
Revises: e7b2c4d9f1a8, f4b2a8d1c9e3
Create Date: 2026-12-17 05:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "a7c3e9f1b2d4"
down_revision = ("e7b2c4d9f1a8", "f4b2a8d1c9e3")
branch_labels = None
depends_on = None

LOCAL_OWNER = "00000000-0000-0000-0000-000000000000"
TABLES = ("buyer_inbox_threads", "buyer_inbox_messages", "buyer_inbox_replies", "buyer_inbox_sources")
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
    if "buyer_inbox_threads" not in tables:
        op.create_table(
            "buyer_inbox_threads",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("marketplace", sa.String(16), nullable=False),
            sa.Column("external_thread_id", sa.String(256), nullable=False),
            sa.Column("conversation_id", sa.String()),
            sa.Column("listing_id", sa.String(256)),
            sa.Column("buyer_name", sa.String(200)),
            sa.Column("listing_title", sa.String(500)),
            sa.Column("unread_count", sa.Integer(), server_default="0", nullable=False),
            sa.Column("last_activity_at", sa.DateTime()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("marketplace IN ('ebay', 'etsy', 'poshmark', 'mercari', 'depop')",
                               name="ck_buyer_inbox_thread_marketplace"),
            sa.UniqueConstraint("user_id", "id", name="uq_buyer_inbox_threads_seller_id"),
            sa.UniqueConstraint("user_id", "marketplace", "external_thread_id",
                                name="uq_buyer_inbox_threads_external"),
        )
        op.create_index("ix_buyer_inbox_threads_user_id", "buyer_inbox_threads", ["user_id"])
        op.create_index("ix_buyer_inbox_threads_conversation_id", "buyer_inbox_threads", ["conversation_id"])
        op.create_index("ix_buyer_inbox_threads_activity", "buyer_inbox_threads", ["user_id", "last_activity_at"])
    if "buyer_inbox_messages" not in tables:
        op.create_table(
            "buyer_inbox_messages",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("thread_id", sa.String(), nullable=False),
            sa.Column("external_message_id", sa.String(256), nullable=False),
            sa.Column("direction", sa.String(8), server_default="buyer", nullable=False),
            sa.Column("kind", sa.String(16), server_default="message", nullable=False),
            sa.Column("body", sa.Text()),
            sa.Column("offer_amount_cents", sa.Integer()),
            sa.Column("currency", sa.String(3)),
            sa.Column("unread", sa.Boolean(), server_default=sa.false(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("direction IN ('buyer', 'seller')", name="ck_buyer_inbox_message_direction"),
            sa.CheckConstraint("kind IN ('message', 'offer')", name="ck_buyer_inbox_message_kind"),
            sa.CheckConstraint("offer_amount_cents IS NULL OR offer_amount_cents > 0",
                               name="ck_buyer_inbox_message_offer_amount"),
            sa.UniqueConstraint("user_id", "thread_id", "external_message_id",
                                name="uq_buyer_inbox_messages_external"),
            sa.ForeignKeyConstraint(["user_id", "thread_id"],
                                    ["buyer_inbox_threads.user_id", "buyer_inbox_threads.id"],
                                    ondelete="CASCADE", name="fk_buyer_inbox_messages_seller_thread",
                                    deferrable=True, initially="DEFERRED"),
        )
        op.create_index("ix_buyer_inbox_messages_user_id", "buyer_inbox_messages", ["user_id"])
        op.create_index("ix_buyer_inbox_messages_thread_created", "buyer_inbox_messages",
                        ["user_id", "thread_id", "created_at"])
    if "buyer_inbox_replies" not in tables:
        op.create_table(
            "buyer_inbox_replies",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("thread_id", sa.String(), nullable=False),
            sa.Column("client_request_id", sa.String(64), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("status", sa.String(12), server_default="pending", nullable=False),
            sa.Column("error_class", sa.String(32)),
            sa.Column("external_message_id", sa.String(256)),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("sent_at", sa.DateTime()),
            sa.CheckConstraint("status IN ('pending', 'sent', 'failed', 'unconfirmed')",
                               name="ck_buyer_inbox_reply_status"),
            sa.UniqueConstraint("user_id", "client_request_id", name="uq_buyer_inbox_replies_request"),
            sa.ForeignKeyConstraint(["user_id", "thread_id"],
                                    ["buyer_inbox_threads.user_id", "buyer_inbox_threads.id"],
                                    ondelete="CASCADE", name="fk_buyer_inbox_replies_seller_thread",
                                    deferrable=True, initially="DEFERRED"),
        )
        op.create_index("ix_buyer_inbox_replies_user_id", "buyer_inbox_replies", ["user_id"])
        op.create_index("ix_buyer_inbox_replies_thread", "buyer_inbox_replies",
                        ["user_id", "thread_id", "created_at"])
    if "buyer_inbox_sources" not in tables:
        op.create_table(
            "buyer_inbox_sources",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("marketplace", sa.String(16), nullable=False),
            sa.Column("state", sa.String(16), server_default="unavailable", nullable=False),
            sa.Column("error_code", sa.String(32)),
            sa.Column("last_success_at", sa.DateTime()),
            sa.Column("last_attempt_at", sa.DateTime()),
            sa.CheckConstraint("marketplace IN ('ebay', 'etsy', 'poshmark', 'mercari', 'depop')",
                               name="ck_buyer_inbox_source_marketplace"),
            sa.CheckConstraint("state IN ('connected', 'signed_out', 'error', 'unavailable')",
                               name="ck_buyer_inbox_source_state"),
            sa.UniqueConstraint("user_id", "marketplace", name="uq_buyer_inbox_sources_marketplace"),
        )
        op.create_index("ix_buyer_inbox_sources_user_id", "buyer_inbox_sources", ["user_id"])
    if bind.dialect.name != "postgresql":
        return
    for table in TABLES:
        _enable_rls(bind, table)
    op.execute("""
        CREATE FUNCTION anteroom_private.unregister_seller_push_device(device_token text)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE
            removed integer;
            owner_id text := anteroom_private.seller_id();
        BEGIN
            IF char_length(device_token) < 16 OR char_length(device_token) > 256
               OR device_token !~ '^[0-9a-f]+$' THEN
                RETURN false;
            END IF;
            DELETE FROM public.seller_push_devices
             WHERE token = device_token
               AND (user_id = owner_id OR user_id = '00000000-0000-0000-0000-000000000000');
            GET DIAGNOSTICS removed = ROW_COUNT;
            RETURN removed > 0;
        END $$;
        REVOKE ALL ON FUNCTION anteroom_private.unregister_seller_push_device(text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION anteroom_private.unregister_seller_push_device(text) TO anteroom_seller;
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS anteroom_private.unregister_seller_push_device(text)")
    for table in reversed(TABLES):
        op.drop_table(table)
