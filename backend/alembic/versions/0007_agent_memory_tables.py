"""Add agent threads, messages, runs and checkpoints."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0007_agent_memory_tables"
down_revision = "0006_content_versions_and_account_policies"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(inspect(op.get_bind()).get_table_names())
    if "agent_threads" not in tables:
        op.create_table(
            "agent_threads",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("user_id", sa.String(length=36), nullable=False),
            sa.Column("title", sa.String(length=200), nullable=False, server_default="运营会话"),
            sa.Column("account_scope", sa.JSON(), nullable=False),
            sa.Column("summary", sa.String(length=2000), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        )
        op.create_index("ix_agent_threads_user_id", "agent_threads", ["user_id"], unique=False)
        op.create_index("ix_agent_threads_updated_at", "agent_threads", ["updated_at"], unique=False)
    if "agent_messages" not in tables:
        op.create_table(
            "agent_messages",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("thread_id", sa.String(length=36), nullable=False),
            sa.Column("role", sa.String(length=20), nullable=False),
            sa.Column("content", sa.String(length=10000), nullable=False),
            sa.Column("metadata_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["thread_id"], ["agent_threads.id"], ondelete="CASCADE"),
        )
        op.create_index("ix_agent_messages_thread_id", "agent_messages", ["thread_id"], unique=False)
        op.create_index("ix_agent_messages_created_at", "agent_messages", ["created_at"], unique=False)
    if "agent_runs" not in tables:
        op.create_table(
            "agent_runs",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("thread_id", sa.String(length=36), nullable=False),
            sa.Column("prompt_version", sa.String(length=40), nullable=False, server_default="v1"),
            sa.Column("model", sa.String(length=160), nullable=False, server_default="rules"),
            sa.Column("plan", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="planned"),
            sa.Column("usage", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["thread_id"], ["agent_threads.id"], ondelete="CASCADE"),
        )
        op.create_index("ix_agent_runs_thread_id", "agent_runs", ["thread_id"], unique=False)
        op.create_index("ix_agent_runs_status", "agent_runs", ["status"], unique=False)
        op.create_index("ix_agent_runs_updated_at", "agent_runs", ["updated_at"], unique=False)
    if "agent_checkpoints" not in tables:
        op.create_table(
            "agent_checkpoints",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("run_id", sa.String(length=36), nullable=False),
            sa.Column("node", sa.String(length=80), nullable=False),
            sa.Column("state_ref", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["run_id"], ["agent_runs.id"], ondelete="CASCADE"),
        )
        op.create_index("ix_agent_checkpoints_run_id", "agent_checkpoints", ["run_id"], unique=False)
        op.create_index("ix_agent_checkpoints_created_at", "agent_checkpoints", ["created_at"], unique=False)


def downgrade() -> None:
    tables = set(inspect(op.get_bind()).get_table_names())
    if "agent_checkpoints" in tables:
        op.drop_index("ix_agent_checkpoints_created_at", table_name="agent_checkpoints")
        op.drop_index("ix_agent_checkpoints_run_id", table_name="agent_checkpoints")
        op.drop_table("agent_checkpoints")
    if "agent_runs" in tables:
        op.drop_index("ix_agent_runs_updated_at", table_name="agent_runs")
        op.drop_index("ix_agent_runs_status", table_name="agent_runs")
        op.drop_index("ix_agent_runs_thread_id", table_name="agent_runs")
        op.drop_table("agent_runs")
    if "agent_messages" in tables:
        op.drop_index("ix_agent_messages_created_at", table_name="agent_messages")
        op.drop_index("ix_agent_messages_thread_id", table_name="agent_messages")
        op.drop_table("agent_messages")
    if "agent_threads" in tables:
        op.drop_index("ix_agent_threads_updated_at", table_name="agent_threads")
        op.drop_index("ix_agent_threads_user_id", table_name="agent_threads")
        op.drop_table("agent_threads")
