"""Task pause bookkeeping and Action Agent role bindings."""

import sqlalchemy as sa

from alembic import op

revision = "0017_task_pause_and_role_binding"
down_revision = "0016_social_action_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    task_columns = {column["name"] for column in inspector.get_columns("tasks")}
    task_additions = [
        sa.Column("managed_role_id", sa.String(length=36), nullable=True),
        sa.Column("schedule_timezone", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("pause_reason", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paused_by", sa.String(length=36), nullable=True),
        sa.Column("preflight_snapshot", sa.JSON(), nullable=False, server_default="{}"),
    ]
    for column in task_additions:
        if column.name not in task_columns:
            op.add_column("tasks", column)
    template_columns = {column["name"] for column in inspector.get_columns("task_templates")}
    template_additions = [
        sa.Column("managed_role_id", sa.String(length=36), nullable=True),
        sa.Column("schedule_timezone", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("pause_reason", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paused_by", sa.String(length=36), nullable=True),
    ]
    for column in template_additions:
        if column.name not in template_columns:
            op.add_column("task_templates", column)
    task_indexes = {index["name"] for index in inspector.get_indexes("tasks")}
    if "ix_tasks_managed_role_id" not in task_indexes:
        op.create_index("ix_tasks_managed_role_id", "tasks", ["managed_role_id"], unique=False)
    template_indexes = {index["name"] for index in inspector.get_indexes("task_templates")}
    if "ix_task_templates_managed_role_id" not in template_indexes:
        op.create_index("ix_task_templates_managed_role_id", "task_templates", ["managed_role_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_task_templates_managed_role_id", table_name="task_templates")
    op.drop_index("ix_tasks_managed_role_id", table_name="tasks")
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    task_columns = {column["name"] for column in inspector.get_columns("tasks")}
    for column_name in ("preflight_snapshot", "paused_by", "paused_at", "pause_reason", "schedule_timezone", "managed_role_id"):
        if column_name in task_columns:
            op.drop_column("tasks", column_name)
    template_columns = {column["name"] for column in inspector.get_columns("task_templates")}
    for column_name in ("paused_by", "paused_at", "pause_reason", "schedule_timezone", "managed_role_id"):
        if column_name in template_columns:
            op.drop_column("task_templates", column_name)
