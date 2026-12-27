"""Add lifecycle and provenance fields for durable Agent memories."""

import sqlalchemy as sa

from alembic import op

revision = "0022_agent_memory_lifecycle"
down_revision = "0021_agent_memories"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("agent_memories")}
    additions = [
        sa.Column("normalized_key", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="confirmed"),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.5"),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("supersedes_id", sa.String(length=36), nullable=True),
    ]
    for column in additions:
        if column.name not in columns:
            op.add_column("agent_memories", column)
    indexes = {index["name"] for index in inspector.get_indexes("agent_memories")}
    for name, column in (
        ("ix_agent_memories_normalized_key", "normalized_key"),
        ("ix_agent_memories_status", "status"),
        ("ix_agent_memories_last_used_at", "last_used_at"),
        ("ix_agent_memories_supersedes_id", "supersedes_id"),
    ):
        if name not in indexes:
            op.create_index(name, "agent_memories", [column])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    indexes = {index["name"] for index in inspector.get_indexes("agent_memories")}
    for name in (
        "ix_agent_memories_supersedes_id",
        "ix_agent_memories_last_used_at",
        "ix_agent_memories_status",
        "ix_agent_memories_normalized_key",
    ):
        if name in indexes:
            op.drop_index(name, table_name="agent_memories")
    columns = {column["name"] for column in inspector.get_columns("agent_memories")}
    for name in ("supersedes_id", "last_used_at", "confidence", "status", "normalized_key"):
        if name in columns:
            op.drop_column("agent_memories", name)
