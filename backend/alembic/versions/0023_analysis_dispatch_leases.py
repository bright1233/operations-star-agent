"""Add durable dispatch leases for asynchronous analysis runs."""

import sqlalchemy as sa

from alembic import op

revision = "0023_analysis_dispatch_leases"
down_revision = "0022_agent_memory_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("analysis_runs")}
    additions = [
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dispatch_attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dispatch_lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("celery_task_id", sa.String(length=160), nullable=True),
        sa.Column("queue_name", sa.String(length=32), nullable=False, server_default="browser"),
    ]
    for column in additions:
        if column.name not in columns:
            op.add_column("analysis_runs", column)
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("analysis_runs")}
    for name, column in (
        ("ix_analysis_runs_queued_at", "queued_at"),
        ("ix_analysis_runs_dispatch_lease_expires_at", "dispatch_lease_expires_at"),
        ("ix_analysis_runs_celery_task_id", "celery_task_id"),
    ):
        if name not in indexes:
            op.create_index(name, "analysis_runs", [column])


def downgrade() -> None:
    bind = op.get_bind()
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("analysis_runs")}
    for name in (
        "ix_analysis_runs_celery_task_id",
        "ix_analysis_runs_dispatch_lease_expires_at",
        "ix_analysis_runs_queued_at",
    ):
        if name in indexes:
            op.drop_index(name, table_name="analysis_runs")
    columns = {column["name"] for column in sa.inspect(bind).get_columns("analysis_runs")}
    for name in ("queue_name", "celery_task_id", "dispatch_lease_expires_at", "dispatch_attempt", "queued_at"):
        if name in columns:
            op.drop_column("analysis_runs", name)
