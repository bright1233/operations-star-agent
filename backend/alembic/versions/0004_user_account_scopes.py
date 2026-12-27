"""Add per-user X account scope assignments."""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "0004_user_account_scopes"
down_revision = "0003_analysis_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "user_account_scopes" not in inspect(bind).get_table_names():
        op.create_table(
            "user_account_scopes",
            sa.Column("user_id", sa.String(36), nullable=False),
            sa.Column("account_id", sa.String(36), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["account_id"], ["x_accounts.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("user_id", "account_id"),
            sa.UniqueConstraint("user_id", "account_id", name="uq_user_account_scope"),
        )
    index_names = {item["name"] for item in inspect(bind).get_indexes("user_account_scopes")}
    if "ix_user_account_scopes_user_id" not in index_names:
        op.create_index("ix_user_account_scopes_user_id", "user_account_scopes", ["user_id"])
    if "ix_user_account_scopes_account_id" not in index_names:
        op.create_index("ix_user_account_scopes_account_id", "user_account_scopes", ["account_id"])


def downgrade() -> None:
    op.drop_index("ix_user_account_scopes_account_id", table_name="user_account_scopes")
    op.drop_index("ix_user_account_scopes_user_id", table_name="user_account_scopes")
    op.drop_table("user_account_scopes")
