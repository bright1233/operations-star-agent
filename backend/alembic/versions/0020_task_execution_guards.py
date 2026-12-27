"""Add durable Worker execution and permission guards to tasks."""

import sqlalchemy as sa

from alembic import op

revision = "0020_task_execution_guards"
down_revision = "0019_agent_graph_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("tasks")}
    if "execution_token" not in columns:
        op.add_column("tasks", sa.Column("execution_token", sa.String(length=64), nullable=True))
    if "execution_attempt" not in columns:
        op.add_column("tasks", sa.Column("execution_attempt", sa.Integer(), nullable=False, server_default="0"))
    if "execution_lease_expires_at" not in columns:
        op.add_column("tasks", sa.Column("execution_lease_expires_at", sa.DateTime(timezone=True), nullable=True))
    if "last_heartbeat_at" not in columns:
        op.add_column("tasks", sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    if "permission_snapshot" not in columns:
        op.add_column("tasks", sa.Column("permission_snapshot", sa.JSON(), nullable=False, server_default="{}"))
    if "permission_version" not in columns:
        op.add_column("tasks", sa.Column("permission_version", sa.Integer(), nullable=False, server_default="0"))
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("tasks")}
    if "ix_tasks_execution_token" not in indexes:
        op.create_index("ix_tasks_execution_token", "tasks", ["execution_token"])


def downgrade() -> None:
    bind = op.get_bind()
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("tasks")}
    if "ix_tasks_execution_token" in indexes:
        op.drop_index("ix_tasks_execution_token", table_name="tasks")
    columns = {column["name"] for column in sa.inspect(bind).get_columns("tasks")}
    for name in (
        "permission_version",
        "permission_snapshot",
        "last_heartbeat_at",
        "execution_lease_expires_at",
        "execution_attempt",
        "execution_token",
    ):
        if name in columns:
            op.drop_column("tasks", name)
