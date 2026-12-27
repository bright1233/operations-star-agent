"""Add revocable user token versions."""

import sqlalchemy as sa

from alembic import op


revision = "0025_user_token_versions"
down_revision = "0024_agent_memory_slots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("users")}
    if "token_version" not in columns:
        op.add_column(
            "users",
            sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("users")}
    if "token_version" in columns:
        op.drop_column("users", "token_version")
