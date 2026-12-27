"""Add task retry tracking fields."""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "0005_task_retry_fields"
down_revision = "0004_user_account_scopes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in inspect(op.get_bind()).get_columns("tasks")}
    if "retry_count" not in columns:
        op.add_column("tasks", sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"))
    if "last_error" not in columns:
        op.add_column("tasks", sa.Column("last_error", sa.String(1000), nullable=True))


def downgrade() -> None:
    columns = {column["name"] for column in inspect(op.get_bind()).get_columns("tasks")}
    if "last_error" in columns:
        op.drop_column("tasks", "last_error")
    if "retry_count" in columns:
        op.drop_column("tasks", "retry_count")
