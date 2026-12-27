"""Add typed competitor, main-post and reply analysis storage."""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "0003_analysis_runs"
down_revision = "0002_metrics_daily"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "competitor_targets" not in tables:
        op.create_table(
            "competitor_targets",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("handle", sa.String(80), nullable=False),
            sa.Column("display_name", sa.String(120), nullable=False, server_default=""),
            sa.Column("notes", sa.String(1000), nullable=False, server_default=""),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_by", sa.String(36), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
            sa.UniqueConstraint("handle"),
        )
        op.create_index("ix_competitor_targets_handle", "competitor_targets", ["handle"])
    if "analysis_runs" not in tables:
        op.create_table(
            "analysis_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("kind", sa.String(32), nullable=False),
            sa.Column("source", sa.String(64), nullable=False, server_default="plugin_json"),
            sa.Column("status", sa.String(32), nullable=False, server_default="created"),
            sa.Column("requested_by", sa.String(36), nullable=False),
            sa.Column("account_id", sa.String(36), nullable=True),
            sa.Column("competitor_handle", sa.String(80), nullable=True),
            sa.Column("item_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("raw_payload", sa.JSON(), nullable=False),
            sa.Column("error_message", sa.String(1000), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["requested_by"], ["users.id"]),
            sa.ForeignKeyConstraint(["account_id"], ["x_accounts.id"]),
        )
        op.create_index("ix_analysis_runs_kind", "analysis_runs", ["kind"])
        op.create_index("ix_analysis_runs_requested_by", "analysis_runs", ["requested_by"])
        op.create_index("ix_analysis_runs_account_id", "analysis_runs", ["account_id"])
    if "analysis_items" not in tables:
        op.create_table(
            "analysis_items",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("run_id", sa.String(36), nullable=False),
            sa.Column("kind", sa.String(32), nullable=False),
            sa.Column("item_key", sa.String(160), nullable=False),
            sa.Column("platform_id", sa.String(160), nullable=True),
            sa.Column("parent_platform_id", sa.String(160), nullable=True),
            sa.Column("author_handle", sa.String(120), nullable=False, server_default=""),
            sa.Column("parent_author_handle", sa.String(120), nullable=False, server_default=""),
            sa.Column("text", sa.String(10000), nullable=False, server_default=""),
            sa.Column("published_at", sa.String(80), nullable=False, server_default=""),
            sa.Column("metric_date", sa.String(10), nullable=False, server_default=""),
            sa.Column("likes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("replies", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("reposts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("views", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("engagement", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("metadata_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["run_id"], ["analysis_runs.id"], ondelete="CASCADE"),
            sa.UniqueConstraint("run_id", "item_key", name="uq_analysis_run_item_key"),
        )
        op.create_index("ix_analysis_items_run_id", "analysis_items", ["run_id"])
        op.create_index("ix_analysis_items_platform_id", "analysis_items", ["platform_id"])
        op.create_index("ix_analysis_items_metric_date", "analysis_items", ["metric_date"])
    if "analysis_relations" not in tables:
        op.create_table(
            "analysis_relations",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("run_id", sa.String(36), nullable=False),
            sa.Column("item_id", sa.String(36), nullable=False),
            sa.Column("parent_item_id", sa.String(36), nullable=True),
            sa.Column("relation_type", sa.String(32), nullable=False, server_default="reply_to"),
            sa.ForeignKeyConstraint(["run_id"], ["analysis_runs.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["item_id"], ["analysis_items.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["parent_item_id"], ["analysis_items.id"], ondelete="SET NULL"),
            sa.UniqueConstraint("run_id", "item_id", "parent_item_id", name="uq_analysis_relation"),
        )
        op.create_index("ix_analysis_relations_run_id", "analysis_relations", ["run_id"])
        op.create_index("ix_analysis_relations_item_id", "analysis_relations", ["item_id"])


def downgrade() -> None:
    op.drop_table("analysis_relations")
    op.drop_table("analysis_items")
    op.drop_table("analysis_runs")
    op.drop_table("competitor_targets")
