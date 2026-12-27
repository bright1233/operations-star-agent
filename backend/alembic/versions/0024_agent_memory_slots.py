"""Add semantic slots for conflicting durable memory values."""

import sqlalchemy as sa

from alembic import op


revision = "0024_agent_memory_slots"
down_revision = "0023_analysis_dispatch_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("agent_memories")}
    if "slot_key" not in columns:
        op.add_column(
            "agent_memories",
            sa.Column("slot_key", sa.String(length=80), nullable=False, server_default=""),
        )
    indexes = {index["name"] for index in inspector.get_indexes("agent_memories")}
    if "ix_agent_memories_slot_key" not in indexes:
        op.create_index("ix_agent_memories_slot_key", "agent_memories", ["slot_key"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    indexes = {index["name"] for index in inspector.get_indexes("agent_memories")}
    if "ix_agent_memories_slot_key" in indexes:
        op.drop_index("ix_agent_memories_slot_key", table_name="agent_memories")
    columns = {column["name"] for column in inspector.get_columns("agent_memories")}
    if "slot_key" in columns:
        op.drop_column("agent_memories", "slot_key")
