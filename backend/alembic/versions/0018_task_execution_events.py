"""Add append-only task execution events for recovery and UI timelines."""

import sqlalchemy as sa

from alembic import op


revision = "0018_task_execution_events"
down_revision = "0017_task_pause_and_role_binding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "task_execution_events" in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        "task_execution_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="info"),
        sa.Column("message", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("payload_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_task_execution_events_task_id", "task_execution_events", ["task_id"])
    op.create_index("ix_task_execution_events_event_type", "task_execution_events", ["event_type"])
    op.create_index("ix_task_execution_events_status", "task_execution_events", ["status"])
    op.create_index("ix_task_execution_events_created_at", "task_execution_events", ["created_at"])


def downgrade() -> None:
    bind = op.get_bind()
    if "task_execution_events" not in sa.inspect(bind).get_table_names():
        return
    op.drop_index("ix_task_execution_events_created_at", table_name="task_execution_events")
    op.drop_index("ix_task_execution_events_status", table_name="task_execution_events")
    op.drop_index("ix_task_execution_events_event_type", table_name="task_execution_events")
    op.drop_index("ix_task_execution_events_task_id", table_name="task_execution_events")
    op.drop_table("task_execution_events")
