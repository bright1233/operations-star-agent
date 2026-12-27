"""Add account policies and immutable content versions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0006_content_versions_and_account_policies"
down_revision = "0005_task_retry_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "account_policies" not in tables:
        op.create_table(
            "account_policies",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("account_id", sa.String(length=36), nullable=False),
            sa.Column("persona", sa.String(length=4000), nullable=False, server_default=""),
            sa.Column("language", sa.String(length=40), nullable=False, server_default="English"),
            sa.Column("timezone", sa.String(length=80), nullable=False, server_default="UTC"),
            sa.Column("allowed_topics", sa.JSON(), nullable=False),
            sa.Column("blocked_topics", sa.JSON(), nullable=False),
            sa.Column("limits", sa.JSON(), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["account_id"], ["x_accounts.id"], ondelete="CASCADE"),
            sa.UniqueConstraint("account_id"),
        )
        op.create_index("ix_account_policies_account_id", "account_policies", ["account_id"], unique=False)
    if "content_versions" not in tables:
        op.create_table(
            "content_versions",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("content_id", sa.String(length=36), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("body", sa.String(length=10000), nullable=False),
            sa.Column("media_refs", sa.JSON(), nullable=False),
            sa.Column("created_by", sa.String(length=36), nullable=False),
            sa.Column("source", sa.String(length=32), nullable=False, server_default="manual"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["content_id"], ["content_items.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
            sa.UniqueConstraint("content_id", "version", name="uq_content_version"),
        )
        op.create_index("ix_content_versions_content_id", "content_versions", ["content_id"], unique=False)
        op.create_index("ix_content_versions_created_by", "content_versions", ["created_by"], unique=False)
        op.create_index("ix_content_versions_created_at", "content_versions", ["created_at"], unique=False)


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "content_versions" in tables:
        op.drop_index("ix_content_versions_created_at", table_name="content_versions")
        op.drop_index("ix_content_versions_created_by", table_name="content_versions")
        op.drop_index("ix_content_versions_content_id", table_name="content_versions")
        op.drop_table("content_versions")
    if "account_policies" in tables:
        op.drop_index("ix_account_policies_account_id", table_name="account_policies")
        op.drop_table("account_policies")
