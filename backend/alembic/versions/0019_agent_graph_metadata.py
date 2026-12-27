"""Persist Agent graph versions and structured handoffs."""

import sqlalchemy as sa

from alembic import op

revision = "0019_agent_graph_metadata"
down_revision = "0018_task_execution_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "graph_version" not in {column["name"] for column in inspector.get_columns("agent_runs")}:
        op.add_column(
            "agent_runs",
            sa.Column("graph_version", sa.String(length=80), nullable=False, server_default="unknown"),
        )
        op.create_index("ix_agent_runs_graph_version", "agent_runs", ["graph_version"])
    if "agent_handoffs" not in inspector.get_table_names():
        op.create_table(
            "agent_handoffs",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("run_id", sa.String(length=36), nullable=False),
            sa.Column("from_agent", sa.String(length=80), nullable=False),
            sa.Column("to_agent", sa.String(length=80), nullable=False),
            sa.Column("handoff_type", sa.String(length=80), nullable=False, server_default="evidence_bundle"),
            sa.Column("payload_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
            sa.Column("source_run_id", sa.String(length=36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["run_id"], ["agent_runs.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_agent_handoffs_run_id", "agent_handoffs", ["run_id"])
        op.create_index("ix_agent_handoffs_from_agent", "agent_handoffs", ["from_agent"])
        op.create_index("ix_agent_handoffs_to_agent", "agent_handoffs", ["to_agent"])
        op.create_index("ix_agent_handoffs_created_at", "agent_handoffs", ["created_at"])


def downgrade() -> None:
    bind = op.get_bind()
    if "agent_handoffs" in sa.inspect(bind).get_table_names():
        op.drop_index("ix_agent_handoffs_created_at", table_name="agent_handoffs")
        op.drop_index("ix_agent_handoffs_to_agent", table_name="agent_handoffs")
        op.drop_index("ix_agent_handoffs_from_agent", table_name="agent_handoffs")
        op.drop_index("ix_agent_handoffs_run_id", table_name="agent_handoffs")
        op.drop_table("agent_handoffs")
    columns = {column["name"] for column in sa.inspect(bind).get_columns("agent_runs")}
    if "graph_version" in columns:
        op.drop_index("ix_agent_runs_graph_version", table_name="agent_runs")
        op.drop_column("agent_runs", "graph_version")
