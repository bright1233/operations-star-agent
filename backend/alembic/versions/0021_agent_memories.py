"""Add account-scoped durable Agent memories."""

import sqlalchemy as sa

from alembic import op

revision = "0021_agent_memories"
down_revision = "0020_task_execution_guards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "agent_memories" in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        "agent_memories",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("account_id", sa.String(length=36), sa.ForeignKey("x_accounts.id", ondelete="CASCADE"), nullable=True),
        sa.Column("managed_role_id", sa.String(length=36), nullable=True),
        sa.Column("memory_type", sa.String(length=40), nullable=False),
        sa.Column("content", sa.String(length=8000), nullable=False),
        sa.Column("source_ref", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("metadata_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("importance", sa.Float(), nullable=False, server_default="0.5"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_memories_user_id", "agent_memories", ["user_id"])
    op.create_index("ix_agent_memories_account_id", "agent_memories", ["account_id"])
    op.create_index("ix_agent_memories_managed_role_id", "agent_memories", ["managed_role_id"])
    op.create_index("ix_agent_memories_memory_type", "agent_memories", ["memory_type"])
    op.create_index("ix_agent_memories_expires_at", "agent_memories", ["expires_at"])
    op.create_index("ix_agent_memories_active", "agent_memories", ["active"])


def downgrade() -> None:
    bind = op.get_bind()
    if "agent_memories" not in sa.inspect(bind).get_table_names():
        return
    for name in (
        "ix_agent_memories_active",
        "ix_agent_memories_expires_at",
        "ix_agent_memories_memory_type",
        "ix_agent_memories_managed_role_id",
        "ix_agent_memories_account_id",
        "ix_agent_memories_user_id",
    ):
        op.drop_index(name, table_name="agent_memories")
    op.drop_table("agent_memories")
