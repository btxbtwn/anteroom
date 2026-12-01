"""Remove Depop Cloud sign-ins, keeping the audit history.

Revision ID: 5d83c1a9f4e2
Revises: d2a6c81f3e57
"""
from __future__ import annotations

from alembic import op


revision = "5d83c1a9f4e2"
down_revision = "d2a6c81f3e57"
branch_labels = None
depends_on = None

SLOT = "cloud-session-depop"


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # Match the seller's full Vault name as well as the referenced ID.
        op.execute(f"""
            DO $$ BEGIN
                IF to_regclass('vault.secrets') IS NOT NULL THEN
                    DELETE FROM vault.secrets AS secret
                    USING public.user_secret_references AS reference
                    WHERE reference.account = '{SLOT}'
                      AND secret.id = reference.secret_id
                      AND secret.name = 'anteroom:' || reference.user_id || ':' || '{SLOT}';
                END IF;
            END $$
        """)
    op.execute(f"DELETE FROM user_secret_references WHERE account = '{SLOT}'")
    op.execute("DELETE FROM cloud_operation_journals WHERE marketplace = 'depop'")
    op.execute("DELETE FROM cloud_marketplace_sessions WHERE marketplace = 'depop'")


def downgrade() -> None:
    # Deleted sign-ins cannot be restored.
    pass
