"""Hashed tokens for the hosted browser relay background worker.

Revision ID: b4e7c2a9d1f3
Revises: 6a649e36256c
Create Date: 2026-12-18 09:50:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "b4e7c2a9d1f3"
down_revision = "6a649e36256c"
branch_labels = None
depends_on = None

TABLE = "browser_relay_tokens"
LOCAL_OWNER = "00000000-0000-0000-0000-000000000000"
OWNER = (
    "user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
    "AND user_id <> '00000000-0000-0000-0000-000000000000'"
)


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if TABLE not in tables:
        op.create_table(
            "browser_relay_tokens",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(36), server_default=LOCAL_OWNER, nullable=False),
            sa.Column("token_hash", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("token_hash", name="uq_browser_relay_tokens_hash"),
        )
        op.create_index("ix_browser_relay_tokens_user_id", "browser_relay_tokens", ["user_id"])
        op.create_index("ix_browser_relay_tokens_owner_expires", "browser_relay_tokens", ["user_id", "expires_at"])

    if bind.dialect.name != "postgresql":
        return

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

    op.execute("""
        CREATE FUNCTION anteroom_private.resolve_browser_relay_token(target_owner text, expected_hash text)
        RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
        BEGIN
            IF target_owner IS NULL
               OR target_owner = '00000000-0000-0000-0000-000000000000'
               OR expected_hash IS NULL
               OR length(expected_hash) <> 64 THEN
                RETURN false;
            END IF;
            RETURN EXISTS (
                SELECT 1 FROM public.browser_relay_tokens
                WHERE user_id = target_owner
                  AND token_hash = expected_hash
                  AND revoked_at IS NULL
                  AND expires_at > now()
            );
        END $$;
        REVOKE ALL ON FUNCTION anteroom_private.resolve_browser_relay_token(text, text)
            FROM PUBLIC, anteroom_seller;
    """)
    op.execute("""
        CREATE FUNCTION anteroom_private.revoke_browser_relay_token(target_owner text, expected_hash text)
        RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = '' AS $$
        BEGIN
            IF target_owner IS NULL
               OR target_owner = '00000000-0000-0000-0000-000000000000'
               OR expected_hash IS NULL
               OR length(expected_hash) <> 64 THEN
                RETURN false;
            END IF;
            UPDATE public.browser_relay_tokens
            SET revoked_at = now()
            WHERE user_id = target_owner
              AND token_hash = expected_hash
              AND revoked_at IS NULL;
            RETURN FOUND;
        END $$;
        REVOKE ALL ON FUNCTION anteroom_private.revoke_browser_relay_token(text, text)
            FROM PUBLIC, anteroom_seller;
    """)
    if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = 'anteroom_api'")):
        op.execute("GRANT USAGE ON SCHEMA anteroom_private TO anteroom_api")
        op.execute(
            "GRANT EXECUTE ON FUNCTION anteroom_private.resolve_browser_relay_token(text, text) TO anteroom_api"
        )
        op.execute(
            "GRANT EXECUTE ON FUNCTION anteroom_private.revoke_browser_relay_token(text, text) TO anteroom_api"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS anteroom_private.resolve_browser_relay_token(text, text)")
        op.execute("DROP FUNCTION IF EXISTS anteroom_private.revoke_browser_relay_token(text, text)")
    if TABLE in set(sa.inspect(bind).get_table_names()):
        op.drop_table(TABLE)
