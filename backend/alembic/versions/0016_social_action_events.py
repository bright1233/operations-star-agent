"""Track confirmed outbound social actions separately from received metrics."""

import sqlalchemy as sa

from alembic import op


revision = "0016_social_action_events"
down_revision = "0015_test_account_isolation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "social_action_events" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "social_action_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("account_id", sa.String(length=36), nullable=False),
        sa.Column("action_type", sa.String(length=32), nullable=False),
        sa.Column("target_platform_id", sa.String(length=160), nullable=False),
        sa.Column("metric_date", sa.String(length=10), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="success"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_event_id", sa.String(length=240), nullable=False, server_default=""),
        sa.Column("metadata_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["account_id"], ["x_accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "task_id",
            "account_id",
            "action_type",
            "target_platform_id",
            name="uq_social_action_task_target",
        ),
    )
    op.create_index("ix_social_action_events_task_id", "social_action_events", ["task_id"])
    op.create_index("ix_social_action_events_account_id", "social_action_events", ["account_id"])
    op.create_index("ix_social_action_events_action_type", "social_action_events", ["action_type"])
    op.create_index("ix_social_action_events_metric_date", "social_action_events", ["metric_date"])
    op.create_index("ix_social_action_events_status", "social_action_events", ["status"])
    op.create_index("ix_social_action_events_occurred_at", "social_action_events", ["occurred_at"])


def downgrade() -> None:
    if "social_action_events" not in sa.inspect(op.get_bind()).get_table_names():
        return
    op.drop_index("ix_social_action_events_occurred_at", table_name="social_action_events")
    op.drop_index("ix_social_action_events_status", table_name="social_action_events")
    op.drop_index("ix_social_action_events_metric_date", table_name="social_action_events")
    op.drop_index("ix_social_action_events_action_type", table_name="social_action_events")
    op.drop_index("ix_social_action_events_account_id", table_name="social_action_events")
    op.drop_index("ix_social_action_events_task_id", table_name="social_action_events")
    op.drop_table("social_action_events")
