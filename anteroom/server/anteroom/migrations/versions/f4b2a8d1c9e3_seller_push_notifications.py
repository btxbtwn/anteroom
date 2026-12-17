"""Seller push notification preferences, devices and deliveries.

Revision ID: f4b2a8d1c9e3
Revises: c81d5e4b2903
Create Date: 2026-12-16 20:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "f4b2a8d1c9e3"
down_revision = "c81d5e4b2903"
branch_labels = None
depends_on = None

LOCAL_OWNER = "00000000-0000-0000-0000-000000000000"
TABLES = (
    "seller_push_preferences",
    "seller_push_devices",
    "seller_push_deliveries",
)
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
    if "seller_push_preferences" not in tables:
        op.create_table(
            "seller_push_preferences",
            sa.Column("user_id", sa.String(36), primary_key=True),
            sa.Column("enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
            sa.Column("kinds", sa.JSON(), server_default="{}", nullable=False),
            sa.Column("sales_started_at", sa.DateTime()),
            sa.Column("next_check_at", sa.DateTime()),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_seller_push_preferences_user_id", "seller_push_preferences", ["user_id"])
        op.create_index(
            "ix_seller_push_preferences_due", "seller_push_preferences", ["next_check_at"],
            postgresql_where=sa.text("enabled"), sqlite_where=sa.text("enabled"),
        )
    if "seller_push_devices" not in tables:
        op.create_table(
            "seller_push_devices",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("token", sa.String(256), nullable=False),
            sa.Column("platform", sa.String(16), server_default="ios", nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("platform IN ('ios')", name="ck_seller_push_device_platform"),
            sa.UniqueConstraint("token", name="uq_seller_push_devices_token"),
        )
        op.create_index("ix_seller_push_devices_user_id", "seller_push_devices", ["user_id"])
    if "seller_push_deliveries" not in tables:
        op.create_table(
            "seller_push_deliveries",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("kind", sa.String(32), nullable=False),
            sa.Column("dedup_key", sa.String(), nullable=False),
            sa.Column("status", sa.String(12), server_default="pending", nullable=False),
            sa.Column("error_class", sa.String(32)),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("sent_at", sa.DateTime()),
            sa.Column("cleared_at", sa.DateTime()),
            sa.CheckConstraint("status IN ('pending', 'sent', 'failed', 'skipped')",
                               name="ck_seller_push_delivery_status"),
        )
        op.create_index("ix_seller_push_deliveries_user_id", "seller_push_deliveries", ["user_id"])
        op.create_index("ix_seller_push_delivery_history", "seller_push_deliveries", ["created_at", "user_id"])
        op.create_index(
            "uq_seller_push_open_delivery", "seller_push_deliveries", ["user_id", "kind", "dedup_key"],
            unique=True, postgresql_where=sa.text("cleared_at IS NULL"), sqlite_where=sa.text("cleared_at IS NULL"),
        )
    if bind.dialect.name != "postgresql":
        return
    for table in TABLES:
        _enable_rls(bind, table)

    op.execute("""
        CREATE FUNCTION anteroom_private.due_seller_push_owners(check_at timestamp)
        RETURNS SETOF text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
            SELECT preferences.user_id::text FROM public.seller_push_preferences AS preferences
            WHERE preferences.enabled AND preferences.next_check_at <= check_at
              AND preferences.user_id <> '00000000-0000-0000-0000-000000000000'
              AND NOT EXISTS (
                  SELECT FROM anteroom_private.account_cleanup AS cleanup
                  WHERE cleanup.user_id = preferences.user_id::uuid
              )
            ORDER BY preferences.next_check_at, preferences.user_id
            LIMIT 100
        $$;
        REVOKE ALL ON FUNCTION anteroom_private.due_seller_push_owners(timestamp) FROM PUBLIC, anteroom_seller;
    """)
    if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname='anteroom_api'")):
        op.execute("GRANT USAGE ON SCHEMA anteroom_private TO anteroom_api")
        op.execute("GRANT EXECUTE ON FUNCTION anteroom_private.due_seller_push_owners(timestamp) TO anteroom_api")

    op.execute("""
        CREATE FUNCTION anteroom_private.claim_seller_push_device(device_token text, device_platform text)
        RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE
            owner_id text := anteroom_private.seller_id();
            claimed_id text;
        BEGIN
            IF device_platform <> 'ios' THEN
                RAISE EXCEPTION 'unsupported push device platform';
            END IF;
            IF char_length(device_token) < 16 OR char_length(device_token) > 256
               OR device_token !~ '^[0-9a-f]+$' THEN
                RAISE EXCEPTION 'invalid push device token';
            END IF;
            DELETE FROM public.seller_push_devices
             WHERE token = device_token AND user_id <> owner_id;
            INSERT INTO public.seller_push_devices
                (id, user_id, token, platform, created_at, last_seen_at)
            VALUES
                (left(replace(gen_random_uuid()::text, '-', ''), 12), owner_id, device_token,
                 device_platform, timezone('UTC', statement_timestamp()), timezone('UTC', statement_timestamp()))
            ON CONFLICT (token) DO UPDATE
                SET user_id = EXCLUDED.user_id,
                    platform = EXCLUDED.platform,
                    last_seen_at = EXCLUDED.last_seen_at
            RETURNING id INTO claimed_id;
            RETURN claimed_id;
        END $$;
        REVOKE ALL ON FUNCTION anteroom_private.claim_seller_push_device(text, text) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION anteroom_private.claim_seller_push_device(text, text) TO anteroom_seller;
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS anteroom_private.claim_seller_push_device(text, text)")
        op.execute("DROP FUNCTION IF EXISTS anteroom_private.due_seller_push_owners(timestamp)")
    for table in reversed(TABLES):
        op.drop_table(table)
