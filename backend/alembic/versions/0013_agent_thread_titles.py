"""Track the source and lock state of generated agent thread titles."""

import sqlalchemy as sa

from alembic import op

revision = "0013_agent_thread_titles"
down_revision = "0012_analysis_item_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("agent_threads")}
    if "title_source" not in columns:
        op.add_column(
            "agent_threads",
            sa.Column("title_source", sa.String(length=20), nullable=False, server_default="default"),
        )
    if "title_locked" not in columns:
        op.add_column(
            "agent_threads",
            sa.Column("title_locked", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if "title_generated_at" not in columns:
        op.add_column(
            "agent_threads",
            sa.Column("title_generated_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("agent_threads")}
    if "title_generated_at" in columns:
        op.drop_column("agent_threads", "title_generated_at")
    if "title_locked" in columns:
        op.drop_column("agent_threads", "title_locked")
    if "title_source" in columns:
        op.drop_column("agent_threads", "title_source")
