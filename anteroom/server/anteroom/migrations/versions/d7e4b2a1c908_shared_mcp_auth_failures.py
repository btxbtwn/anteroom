"""Shared PostgreSQL backing store for hosted MCP failed-auth rate limiting (#2671).

Creates an internal ``anteroom_private.mcp_auth_failures`` table and SECURITY DEFINER
helpers so failed auth attempts on ``/api/mcp`` and ``/api/mcp/photo-uploads/{upload_id}``
are enforced consistently across multiple hosted Fly.io replicas with bounded storage.

Revision ID: d7e4b2a1c908
Revises: d2f6a8c1e4b9
Create Date: 2026-12-24 05:07:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "d7e4b2a1c908"
down_revision = "d2f6a8c1e4b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("""
        CREATE SCHEMA IF NOT EXISTS anteroom_private;

        CREATE TABLE IF NOT EXISTS anteroom_private.mcp_auth_failures (
            client_key text PRIMARY KEY,
            window_start timestamptz NOT NULL,
            failure_count integer NOT NULL DEFAULT 1,
            updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS ix_mcp_auth_failures_updated_at
            ON anteroom_private.mcp_auth_failures (updated_at);
        REVOKE ALL ON TABLE anteroom_private.mcp_auth_failures FROM PUBLIC, anteroom_seller;
    """)

    for role in ("anon", "authenticated"):
        if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}):
            op.execute(f"REVOKE ALL ON TABLE anteroom_private.mcp_auth_failures FROM {role}")

    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.is_mcp_auth_rate_limited(
            p_key text,
            p_window_seconds integer,
            p_max_failures integer
        )
        RETURNS boolean
        LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
        BEGIN
            IF p_key IS NULL OR p_key = '' OR length(p_key) > 256 THEN
                RETURN false;
            END IF;
            RETURN EXISTS (
                SELECT 1
                FROM anteroom_private.mcp_auth_failures AS f
                WHERE f.client_key = p_key
                  AND f.window_start > now() - make_interval(secs => GREATEST(1, p_window_seconds))
                  AND f.failure_count >= GREATEST(1, p_max_failures)
            );
        END $$;

        CREATE OR REPLACE FUNCTION anteroom_private.record_mcp_auth_failure(
            p_key text,
            p_window_seconds integer,
            p_max_keys integer
        )
        RETURNS integer
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = '' AS $$
        DECLARE
            win_secs integer := GREATEST(1, p_window_seconds);
            cap integer := GREATEST(1, p_max_keys);
            cutoff timestamptz := now() - make_interval(secs => win_secs);
            current_count integer;
            total_keys integer;
        BEGIN
            IF p_key IS NULL OR p_key = '' OR length(p_key) > 256 THEN
                RETURN 0;
            END IF;

            INSERT INTO anteroom_private.mcp_auth_failures (client_key, window_start, failure_count, updated_at)
            VALUES (p_key, now(), 1, now())
            ON CONFLICT (client_key) DO UPDATE
            SET
                window_start = CASE
                    WHEN anteroom_private.mcp_auth_failures.window_start > cutoff
                    THEN anteroom_private.mcp_auth_failures.window_start
                    ELSE now()
                END,
                failure_count = CASE
                    WHEN anteroom_private.mcp_auth_failures.window_start > cutoff
                    THEN anteroom_private.mcp_auth_failures.failure_count + 1
                    ELSE 1
                END,
                updated_at = now()
            RETURNING failure_count INTO current_count;

            -- Bounded storage cleanup: drop expired windows and evict oldest entries if over cap.
            DELETE FROM anteroom_private.mcp_auth_failures
            WHERE window_start <= cutoff;

            SELECT count(*) INTO total_keys FROM anteroom_private.mcp_auth_failures;
            IF total_keys > cap THEN
                DELETE FROM anteroom_private.mcp_auth_failures
                WHERE client_key IN (
                    SELECT client_key
                    FROM anteroom_private.mcp_auth_failures
                    WHERE client_key <> p_key
                    ORDER BY updated_at ASC
                    LIMIT (total_keys - cap)
                );
            END IF;

            RETURN current_count;
        END $$;

        CREATE OR REPLACE FUNCTION anteroom_private.clear_mcp_auth_failures(p_key text DEFAULT NULL)
        RETURNS void
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = '' AS $$
        BEGIN
            IF p_key IS NULL THEN
                DELETE FROM anteroom_private.mcp_auth_failures;
            ELSE
                DELETE FROM anteroom_private.mcp_auth_failures WHERE client_key = p_key;
            END IF;
        END $$;

        REVOKE ALL ON FUNCTION anteroom_private.is_mcp_auth_rate_limited(text, integer, integer) FROM PUBLIC, anteroom_seller;
        REVOKE ALL ON FUNCTION anteroom_private.record_mcp_auth_failure(text, integer, integer) FROM PUBLIC, anteroom_seller;
        REVOKE ALL ON FUNCTION anteroom_private.clear_mcp_auth_failures(text) FROM PUBLIC, anteroom_seller;
    """)

    if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname = 'anteroom_api'")):
        op.execute("GRANT USAGE ON SCHEMA anteroom_private TO anteroom_api")
        op.execute("GRANT EXECUTE ON FUNCTION anteroom_private.is_mcp_auth_rate_limited(text, integer, integer) TO anteroom_api")
        op.execute("GRANT EXECUTE ON FUNCTION anteroom_private.record_mcp_auth_failure(text, integer, integer) TO anteroom_api")
        op.execute("GRANT EXECUTE ON FUNCTION anteroom_private.clear_mcp_auth_failures(text) TO anteroom_api")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("""
        DROP FUNCTION IF EXISTS anteroom_private.clear_mcp_auth_failures(text);
        DROP FUNCTION IF EXISTS anteroom_private.record_mcp_auth_failure(text, integer, integer);
        DROP FUNCTION IF EXISTS anteroom_private.is_mcp_auth_rate_limited(text, integer, integer);
        DROP TABLE IF EXISTS anteroom_private.mcp_auth_failures;
    """)
