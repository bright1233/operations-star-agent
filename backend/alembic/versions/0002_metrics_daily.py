"""Add daily account metrics."""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "0002_metrics_daily"
down_revision = "0001_baseline_and_scheduled_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "metrics_daily" in inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "metrics_daily",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("account_id", sa.String(length=36), nullable=False),
        sa.Column("metric_date", sa.String(length=10), nullable=False),
        sa.Column("impressions", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("likes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("replies", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reposts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("views", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("posts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["x_accounts.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("account_id", "metric_date", name="uq_metrics_account_day"),
    )
    op.create_index("ix_metrics_daily_account_id", "metrics_daily", ["account_id"])
    op.create_index("ix_metrics_daily_metric_date", "metrics_daily", ["metric_date"])


def downgrade() -> None:
    op.drop_index("ix_metrics_daily_metric_date", table_name="metrics_daily")
    op.drop_index("ix_metrics_daily_account_id", table_name="metrics_daily")
    op.drop_table("metrics_daily")
