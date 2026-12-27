"""Add reusable task templates and recurring schedule metadata."""

import sqlalchemy as sa

from alembic import op

revision = "0010_task_templates"
down_revision = "0009_browser_profiles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("task_templates"):
        return
    op.create_table(
        "task_templates",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("target_accounts", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("params", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("schedule_type", sa.String(length=16), nullable=False, server_default="manual"),
        sa.Column("schedule_config", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_task_templates_name", "task_templates", ["name"])
    op.create_index("ix_task_templates_type", "task_templates", ["type"])
    op.create_index("ix_task_templates_created_by", "task_templates", ["created_by"])
    op.create_index("ix_task_templates_schedule_type", "task_templates", ["schedule_type"])
    op.create_index("ix_task_templates_next_run_at", "task_templates", ["next_run_at"])
    op.create_index("ix_task_templates_enabled", "task_templates", ["enabled"])


def downgrade() -> None:
    op.drop_index("ix_task_templates_enabled", table_name="task_templates")
    op.drop_index("ix_task_templates_next_run_at", table_name="task_templates")
    op.drop_index("ix_task_templates_schedule_type", table_name="task_templates")
    op.drop_index("ix_task_templates_created_by", table_name="task_templates")
    op.drop_index("ix_task_templates_type", table_name="task_templates")
    op.drop_index("ix_task_templates_name", table_name="task_templates")
    op.drop_table("task_templates")
