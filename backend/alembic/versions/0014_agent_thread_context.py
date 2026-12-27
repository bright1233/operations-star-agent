"""Persist structured context for readonly agent conversations."""

import sqlalchemy as sa

from alembic import op


revision = "0014_agent_thread_context"
down_revision = "0013_agent_thread_titles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("agent_threads")}
    if "context_json" not in columns:
        op.add_column(
            "agent_threads",
            sa.Column("context_json", sa.JSON(), nullable=False, server_default="{}"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("agent_threads")}
    if "context_json" in columns:
        op.drop_column("agent_threads", "context_json")
