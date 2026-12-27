"""Persist tasks created from confirmed agent runs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0008_agent_run_task_ids"
down_revision = "0007_agent_memory_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in inspect(op.get_bind()).get_columns("agent_runs")}
    if "task_ids" not in columns:
        op.add_column("agent_runs", sa.Column("task_ids", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    columns = {column["name"] for column in inspect(op.get_bind()).get_columns("agent_runs")}
    if "task_ids" in columns:
        op.drop_column("agent_runs", "task_ids")
