"""Key hosted Vault secrets, actor email, and account deletion by actor_id (#2561).

Revision ID: d4a8e2f1c7b9
Revises: 7d3f9a1c5e2b
Create Date: 2026-12-15 14:40:00.000000

Adds ``anteroom_private.actor_id()`` (reads ``request.jwt.claims.actor``,
falling back to ``sub`` when absent) and updates personal/actor-scoped
SECURITY DEFINER functions so a future workspace session where ``sub != actor``
can never read or delete the workspace owner's Vault secrets, email, login, or
workspace photos:

- ``secret_read`` / ``secret_write`` + ``user_secret_references`` RLS policy:
  strictly scoped to ``actor_id()``.
- ``seller_email_address``: reads the signed-in actor's email in ``auth.users``.
- ``delete_account``: deletes only ``actor_id()``'s Vault secrets, secret
  references, device routes, and ``auth.users`` row.
- ``account_photo_keys``, ``stage_account_deletion``, ``finish_account_deletion``:
  refuse with ``insufficient_privilege`` whenever ``actor_id() <> seller_id()``
  so a non-owner workspace member cannot enumerate workspace photos or fence
  the workspace owner's writes.
"""
from __future__ import annotations

from alembic import op

revision = 'd4a8e2f1c7b9'
down_revision = '7d3f9a1c5e2b'
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != 'postgresql':
        return

    # 1. Add anteroom_private.actor_id() (reads claims.actor, falls back to sub when absent/empty).
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.actor_id()
        RETURNS text LANGUAGE plpgsql STABLE SET search_path = '' AS $$
        DECLARE
            claims jsonb := nullif(current_setting('request.jwt.claims', true), '')::jsonb;
            acting_id text := COALESCE(nullif(claims ->> 'actor', ''), claims ->> 'sub');
        BEGIN
            IF acting_id IS NULL OR acting_id = '00000000-0000-0000-0000-000000000000'
               OR acting_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
                RAISE insufficient_privilege USING MESSAGE = 'A verified seller is required';
            END IF;
            RETURN acting_id;
        END $$
    """)
    op.execute('REVOKE ALL ON FUNCTION anteroom_private.actor_id() FROM PUBLIC')

    # 2. Scope user_secret_references RLS policy to actor (falling back to sub), evaluated once per statement.
    actor_expr = (
        "user_id = (SELECT COALESCE("
        "nullif(nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'actor', ''), "
        "nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub'"
        ")) AND user_id <> '00000000-0000-0000-0000-000000000000'"
    )
    op.execute('DROP POLICY IF EXISTS seller_owner ON public.user_secret_references')
    op.execute(
        'CREATE POLICY seller_owner ON public.user_secret_references AS RESTRICTIVE FOR ALL TO PUBLIC '
        f'USING ({actor_expr}) WITH CHECK ({actor_expr})'
    )

    # 3. Scope Vault secret_read / secret_write to actor_id().
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.secret_read(slot text)
        RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id text := anteroom_private.actor_id(); value text;
        BEGIN
            SELECT secret.decrypted_secret INTO value
            FROM public.user_secret_references AS reference
            JOIN vault.decrypted_secrets AS secret ON secret.id = reference.secret_id
            WHERE reference.user_id = owner_id AND reference.account = slot
              AND secret.name = 'anteroom:' || owner_id || ':' || slot;
            RETURN value;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.secret_write(slot text, value text)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id text := anteroom_private.actor_id(); known_id uuid;
                secret_name text := 'anteroom:' || owner_id || ':' || slot;
        BEGIN
            IF slot IS NULL OR length(slot) < 1 OR length(slot) > 100 OR length(value) > 131072 THEN
                RAISE invalid_parameter_value USING MESSAGE = 'Invalid credential slot';
            END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended('anteroom-secret:' || owner_id || ':' || slot, 0));
            SELECT secret_id INTO known_id FROM public.user_secret_references
                WHERE user_id = owner_id AND account = slot FOR UPDATE;
            IF value IS NULL THEN
                DELETE FROM vault.secrets WHERE id = known_id AND name = secret_name;
                DELETE FROM public.user_secret_references WHERE user_id = owner_id AND account = slot;
            ELSE
                IF known_id IS NULL THEN
                    known_id := vault.create_secret(value, secret_name, 'Anteroom account credential');
                ELSE
                    IF NOT EXISTS (SELECT 1 FROM vault.secrets WHERE id = known_id AND name = secret_name) THEN
                        RAISE insufficient_privilege USING MESSAGE = 'Credential ownership mismatch';
                    END IF;
                    PERFORM vault.update_secret(known_id, value, secret_name, 'Anteroom account credential');
                END IF;
                INSERT INTO public.user_secret_references (id, user_id, account, secret_id)
                    VALUES (replace(gen_random_uuid()::text, '-', ''), owner_id, slot, known_id)
                    ON CONFLICT (user_id, account) DO UPDATE SET secret_id = excluded.secret_id;
            END IF;
        END $$
    """)

    # 4. Scope seller_email_address() to actor_id().
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.seller_email_address()
        RETURNS text LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id text := anteroom_private.actor_id();
        BEGIN
            IF to_regclass('auth.users') IS NULL THEN
                RETURN NULL;
            END IF;
            RETURN (SELECT u.email::text FROM auth.users AS u
                    WHERE u.id = owner_id::uuid AND u.email_confirmed_at IS NOT NULL);
        END $$
    """)

    # 5. Scope delete_account() strictly to actor_id(), and refuse workspace photo/fence deletion when actor <> seller.
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.delete_account()
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id text := anteroom_private.actor_id();
        BEGIN
            -- By name, as secret_write checks: a corrupt reference never reaches another seller's secret.
            IF to_regclass('vault.secrets') IS NOT NULL THEN
                DELETE FROM vault.secrets WHERE name LIKE 'anteroom:' || owner_id || ':%';
            END IF;
            DELETE FROM public.user_secret_references WHERE user_id = owner_id;
            IF to_regclass('anteroom_private.device_routes') IS NOT NULL THEN
                DELETE FROM anteroom_private.device_routes WHERE user_id = owner_id::uuid;
            END IF;
            IF to_regclass('auth.users') IS NOT NULL THEN
                DELETE FROM auth.users WHERE id = owner_id::uuid;
            END IF;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.account_photo_keys()
        RETURNS SETOF text LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
        DECLARE
            owner_id text := anteroom_private.seller_id();
            acting_id text := anteroom_private.actor_id();
        BEGIN
            IF acting_id <> owner_id THEN
                RAISE insufficient_privilege USING MESSAGE = 'Account deletion requires the account owner';
            END IF;
            IF to_regclass('storage.objects') IS NULL THEN
                RETURN;
            END IF;
            -- owner_id is a checked UUID, so it holds no LIKE wildcards.
            RETURN QUERY SELECT object.name FROM storage.objects AS object
                WHERE object.bucket_id = 'anteroom-photos' AND object.name LIKE owner_id || '/%'
                ORDER BY object.name;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.stage_account_deletion()
        RETURNS SETOF text LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE
            owner_text text := anteroom_private.seller_id();
            acting_text text := anteroom_private.actor_id();
            owner_id uuid := owner_text::uuid;
        BEGIN
            IF acting_text <> owner_text THEN
                RAISE insufficient_privilege USING MESSAGE = 'Account deletion requires the account owner';
            END IF;
            INSERT INTO anteroom_private.account_cleanup AS pending (user_id, object_keys)
            VALUES (owner_id, ARRAY(SELECT anteroom_private.account_photo_keys()))
            ON CONFLICT (user_id) DO UPDATE SET object_keys = ARRAY(
                SELECT DISTINCT unnest(pending.object_keys || EXCLUDED.object_keys));
            RETURN QUERY SELECT unnest(object_keys) FROM anteroom_private.account_cleanup
                WHERE user_id = owner_id;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.finish_account_deletion()
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE
            owner_text text := anteroom_private.seller_id();
            acting_text text := anteroom_private.actor_id();
            owner_id uuid := owner_text::uuid;
        BEGIN
            IF acting_text <> owner_text THEN
                RAISE insufficient_privilege USING MESSAGE = 'Account deletion requires the account owner';
            END IF;
            PERFORM anteroom_private.delete_account();
            UPDATE anteroom_private.account_cleanup SET object_keys = ARRAY[]::text[] WHERE user_id = owner_id;
        END $$
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != 'postgresql':
        return

    owner_expr = (
        "user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub') "
        "AND user_id <> '00000000-0000-0000-0000-000000000000'"
    )
    op.execute('DROP POLICY IF EXISTS seller_owner ON public.user_secret_references')
    op.execute(
        'CREATE POLICY seller_owner ON public.user_secret_references AS RESTRICTIVE FOR ALL TO PUBLIC '
        f'USING ({owner_expr}) WITH CHECK ({owner_expr})'
    )
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.secret_read(slot text)
        RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id text := anteroom_private.seller_id(); value text;
        BEGIN
            SELECT secret.decrypted_secret INTO value
            FROM public.user_secret_references AS reference
            JOIN vault.decrypted_secrets AS secret ON secret.id = reference.secret_id
            WHERE reference.user_id = owner_id AND reference.account = slot
              AND secret.name = 'anteroom:' || owner_id || ':' || slot;
            RETURN value;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.secret_write(slot text, value text)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id text := anteroom_private.seller_id(); known_id uuid;
                secret_name text := 'anteroom:' || owner_id || ':' || slot;
        BEGIN
            IF slot IS NULL OR length(slot) < 1 OR length(slot) > 100 OR length(value) > 131072 THEN
                RAISE invalid_parameter_value USING MESSAGE = 'Invalid credential slot';
            END IF;
            PERFORM pg_advisory_xact_lock(hashtextextended('anteroom-secret:' || owner_id || ':' || slot, 0));
            SELECT secret_id INTO known_id FROM public.user_secret_references
                WHERE user_id = owner_id AND account = slot FOR UPDATE;
            IF value IS NULL THEN
                DELETE FROM vault.secrets WHERE id = known_id AND name = secret_name;
                DELETE FROM public.user_secret_references WHERE user_id = owner_id AND account = slot;
            ELSE
                IF known_id IS NULL THEN
                    known_id := vault.create_secret(value, secret_name, 'Anteroom account credential');
                ELSE
                    IF NOT EXISTS (SELECT 1 FROM vault.secrets WHERE id = known_id AND name = secret_name) THEN
                        RAISE insufficient_privilege USING MESSAGE = 'Credential ownership mismatch';
                    END IF;
                    PERFORM vault.update_secret(known_id, value, secret_name, 'Anteroom account credential');
                END IF;
                INSERT INTO public.user_secret_references (id, user_id, account, secret_id)
                    VALUES (replace(gen_random_uuid()::text, '-', ''), owner_id, slot, known_id)
                    ON CONFLICT (user_id, account) DO UPDATE SET secret_id = excluded.secret_id;
            END IF;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.seller_email_address()
        RETURNS text LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id text := anteroom_private.seller_id();
        BEGIN
            IF to_regclass('auth.users') IS NULL THEN
                RETURN NULL;
            END IF;
            RETURN (SELECT u.email::text FROM auth.users AS u
                    WHERE u.id = owner_id::uuid AND u.email_confirmed_at IS NOT NULL);
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.delete_account()
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id text := anteroom_private.seller_id();
        BEGIN
            IF to_regclass('vault.secrets') IS NOT NULL THEN
                DELETE FROM vault.secrets WHERE name LIKE 'anteroom:' || owner_id || ':%';
            END IF;
            DELETE FROM public.user_secret_references WHERE user_id = owner_id;
            IF to_regclass('anteroom_private.device_routes') IS NOT NULL THEN
                DELETE FROM anteroom_private.device_routes WHERE user_id = owner_id::uuid;
            END IF;
            IF to_regclass('auth.users') IS NOT NULL THEN
                DELETE FROM auth.users WHERE id = owner_id::uuid;
            END IF;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.account_photo_keys()
        RETURNS SETOF text LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id text := anteroom_private.seller_id();
        BEGIN
            IF to_regclass('storage.objects') IS NULL THEN
                RETURN;
            END IF;
            RETURN QUERY SELECT object.name FROM storage.objects AS object
                WHERE object.bucket_id = 'anteroom-photos' AND object.name LIKE owner_id || '/%'
                ORDER BY object.name;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.stage_account_deletion()
        RETURNS SETOF text LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id uuid := anteroom_private.seller_id()::uuid;
        BEGIN
            INSERT INTO anteroom_private.account_cleanup AS pending (user_id, object_keys)
            VALUES (owner_id, ARRAY(SELECT anteroom_private.account_photo_keys()))
            ON CONFLICT (user_id) DO UPDATE SET object_keys = ARRAY(
                SELECT DISTINCT unnest(pending.object_keys || EXCLUDED.object_keys));
            RETURN QUERY SELECT unnest(object_keys) FROM anteroom_private.account_cleanup
                WHERE user_id = owner_id;
        END $$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION anteroom_private.finish_account_deletion()
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id uuid := anteroom_private.seller_id()::uuid;
        BEGIN
            PERFORM anteroom_private.delete_account();
            UPDATE anteroom_private.account_cleanup SET object_keys = ARRAY[]::text[] WHERE user_id = owner_id;
        END $$
    """)
    op.execute('DROP FUNCTION IF EXISTS anteroom_private.actor_id()')
