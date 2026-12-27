"""Create the baseline schema and add task scheduling support."""

from sqlalchemy import inspect, text

from alembic import op
from app import models  # noqa: F401
from app.db import Base

revision = "0001_baseline_and_scheduled_at"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if "users" not in inspector.get_table_names():
        Base.metadata.create_all(bind)
        return
    if "tasks" in inspector.get_table_names():
        columns = {column["name"] for column in inspector.get_columns("tasks")}
        if "scheduled_at" not in columns:
            bind.execute(text("ALTER TABLE tasks ADD COLUMN scheduled_at TIMESTAMP"))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if "tasks" in inspector.get_table_names() and "scheduled_at" in {column["name"] for column in inspector.get_columns("tasks")}:
        with op.batch_alter_table("tasks") as batch_op:
            batch_op.drop_column("scheduled_at")
