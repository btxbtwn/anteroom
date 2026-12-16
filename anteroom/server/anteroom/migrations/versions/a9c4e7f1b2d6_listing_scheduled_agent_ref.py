"""Keep the MCP agent identity that scheduled a draft so permission is re-checked before publishing."""

from alembic import op
import sqlalchemy as sa

revision = "a9c4e7f1b2d6"
down_revision = "e5b8c3d1f2a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("listings")}
    if "scheduled_agent_ref" not in columns:
        op.add_column("listings", sa.Column("scheduled_agent_ref", sa.String(length=180), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("listings") as batch_op:
        batch_op.drop_column("scheduled_agent_ref")
