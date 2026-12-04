"""Add seller email preferences and deliveries

Revision ID: 8d7fd4bc4427
Revises: b4e2d9c71a05
Create Date: 2026-12-01 00:24:35.821793
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = '8d7fd4bc4427'
down_revision = 'b4e2d9c71a05'
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    # Adopting a database from before Alembic builds missing tables from the models first.
    if 'seller_email_deliveries' not in tables:
        op.create_table(
            'seller_email_deliveries',
            sa.Column('id', sa.String(), primary_key=True),
            sa.Column('kind', sa.String(32), nullable=False),
            sa.Column('dedup_key', sa.String(), nullable=False),
            sa.Column('status', sa.String(12), server_default='pending', nullable=False),
            sa.Column('error_class', sa.String(32)),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('sent_at', sa.DateTime()),
            sa.Column('cleared_at', sa.DateTime()),
            sa.Column('user_id', sa.String(36), server_default='00000000-0000-0000-0000-000000000000', nullable=False),
            sa.CheckConstraint("status IN ('pending', 'sent', 'failed', 'skipped')", name='ck_seller_email_delivery_status'),
        )
        op.create_index('ix_seller_email_deliveries_user_id', 'seller_email_deliveries', ['user_id'])
        op.create_index('ix_seller_email_delivery_history', 'seller_email_deliveries', ['created_at', 'user_id'])
        op.create_index(
            'uq_seller_email_open_delivery', 'seller_email_deliveries', ['user_id', 'kind', 'dedup_key'], unique=True,
            postgresql_where=sa.text('cleared_at IS NULL'), sqlite_where=sa.text('cleared_at IS NULL'),
        )
    if 'seller_email_preferences' not in tables:
        op.create_table(
            'seller_email_preferences',
            sa.Column('user_id', sa.String(36), primary_key=True),
            sa.Column('enabled', sa.Boolean(), server_default=sa.false(), nullable=False),
            sa.Column('kinds', sa.JSON(), server_default='{}', nullable=False),
            sa.Column('format', sa.String(8), server_default='html', nullable=False),
            sa.Column('include_sku', sa.Boolean(), server_default=sa.false(), nullable=False),
            sa.Column('include_prices', sa.Boolean(), server_default=sa.false(), nullable=False),
            sa.Column('include_marketplace_status', sa.Boolean(), server_default=sa.false(), nullable=False),
            sa.Column('digest_hour', sa.Integer(), server_default='8', nullable=False),
            sa.Column('timezone', sa.String(64)),
            sa.Column('sales_started_at', sa.DateTime()),
            sa.Column('next_check_at', sa.DateTime()),
            sa.Column('last_digest_at', sa.DateTime()),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
            sa.CheckConstraint("format IN ('html', 'plain')", name='ck_seller_email_format'),
            sa.CheckConstraint('digest_hour BETWEEN 0 AND 23', name='ck_seller_email_digest_hour'),
        )
        op.create_index('ix_seller_email_preferences_user_id', 'seller_email_preferences', ['user_id'])
        op.create_index(
            'ix_seller_email_preferences_due', 'seller_email_preferences', ['next_check_at'],
            postgresql_where=sa.text('enabled'), sqlite_where=sa.text('enabled'),
        )

    if bind.dialect.name != 'postgresql':
        return
    owner = ("user_id = (SELECT nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub')"
             " AND user_id <> '00000000-0000-0000-0000-000000000000'")
    for table in ('seller_email_preferences', 'seller_email_deliveries'):
        op.execute(f'ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY')
        op.execute(f'CREATE POLICY seller_owner ON public.{table} AS RESTRICTIVE FOR ALL TO PUBLIC '
                   f'USING ({owner}) WITH CHECK ({owner})')
        op.execute(f'CREATE POLICY seller_access ON public.{table} FOR ALL TO anteroom_seller '
                   'USING (true) WITH CHECK (true)')
        op.execute(f'REVOKE ALL ON TABLE public.{table} FROM PUBLIC')
        for role in ('anon', 'authenticated', 'service_role'):
            if bind.scalar(sa.text('SELECT 1 FROM pg_roles WHERE rolname=:role'), {'role': role}):
                op.execute(f'REVOKE ALL ON TABLE public.{table} FROM {role}')
        op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.{table} TO anteroom_seller')
        op.execute(f'DROP TRIGGER IF EXISTS account_write_guard ON public.{table}')
        op.execute(f'CREATE TRIGGER account_write_guard BEFORE INSERT OR UPDATE ON public.{table} '
                   'FOR EACH ROW EXECUTE FUNCTION anteroom_private.guard_account_write()')

    # A scoped session can look up its own verified email. The caller never
    # supplies an owner, and this function never runs through the Data API.
    op.execute("""
        CREATE FUNCTION anteroom_private.seller_email_address()
        RETURNS text LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
        DECLARE owner_id text := anteroom_private.seller_id();
        BEGIN
            IF to_regclass('auth.users') IS NULL THEN
                RETURN NULL;
            END IF;
            RETURN (SELECT u.email::text FROM auth.users AS u
                    WHERE u.id = owner_id::uuid AND u.email_confirmed_at IS NOT NULL);
        END $$;
        REVOKE ALL ON FUNCTION anteroom_private.seller_email_address() FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION anteroom_private.seller_email_address() TO anteroom_seller;
    """)
    # Only the trusted process login can enumerate due owners.
    op.execute("""
        CREATE FUNCTION anteroom_private.due_seller_email_owners(check_at timestamp)
        RETURNS SETOF text LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
            SELECT preferences.user_id::text FROM public.seller_email_preferences AS preferences
            WHERE preferences.enabled AND preferences.next_check_at <= check_at
              AND preferences.user_id <> '00000000-0000-0000-0000-000000000000'
              AND NOT EXISTS (
                  SELECT FROM anteroom_private.account_cleanup AS cleanup
                  WHERE cleanup.user_id = preferences.user_id::uuid
              )
            ORDER BY preferences.next_check_at, preferences.user_id
            LIMIT 100
        $$;
        REVOKE ALL ON FUNCTION anteroom_private.due_seller_email_owners(timestamp) FROM PUBLIC, anteroom_seller;
    """)
    if bind.scalar(sa.text("SELECT 1 FROM pg_roles WHERE rolname='anteroom_api'")):
        op.execute('GRANT USAGE ON SCHEMA anteroom_private TO anteroom_api')
        op.execute('GRANT EXECUTE ON FUNCTION anteroom_private.due_seller_email_owners(timestamp) TO anteroom_api')
    op.execute("""
        CREATE FUNCTION anteroom_private.seller_email_budget_used(since timestamp)
        RETURNS bigint LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $$
        BEGIN
            PERFORM anteroom_private.seller_id();
            RETURN (SELECT count(*) FROM public.seller_email_deliveries WHERE created_at >= since AND status <> 'skipped');
        END $$;
        REVOKE ALL ON FUNCTION anteroom_private.seller_email_budget_used(timestamp) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION anteroom_private.seller_email_budget_used(timestamp) TO anteroom_seller;
    """)

    op.execute("""
        CREATE FUNCTION anteroom_private.wake_seller_email_for_sale()
        RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
            UPDATE public.seller_email_preferences
               SET next_check_at = timezone('UTC', statement_timestamp())
             WHERE user_id = NEW.user_id AND enabled AND sales_started_at IS NOT NULL
               AND next_check_at > timezone('UTC', statement_timestamp());
            RETURN NEW;
        END $$;
        REVOKE ALL ON FUNCTION anteroom_private.wake_seller_email_for_sale() FROM PUBLIC;
        CREATE TRIGGER wake_seller_email_for_sale
            AFTER INSERT ON public.marketplace_sales
            FOR EACH ROW WHEN (NEW.source = 'marketplace' AND NEW.order_status IN ('paid', 'partially_refunded'))
            EXECUTE FUNCTION anteroom_private.wake_seller_email_for_sale();
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name == 'postgresql':
        op.execute('DROP TRIGGER IF EXISTS wake_seller_email_for_sale ON public.marketplace_sales')
        op.execute('DROP FUNCTION IF EXISTS anteroom_private.wake_seller_email_for_sale()')
        op.execute('DROP FUNCTION IF EXISTS anteroom_private.seller_email_budget_used(timestamp)')
        op.execute('DROP FUNCTION IF EXISTS anteroom_private.due_seller_email_owners(timestamp)')
        op.execute('DROP FUNCTION IF EXISTS anteroom_private.seller_email_address()')
    op.drop_table('seller_email_deliveries')
    op.drop_table('seller_email_preferences')
