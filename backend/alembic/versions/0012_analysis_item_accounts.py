"""Track account ownership for imported analysis items.

Revision ID: 0012_analysis_item_accounts
Revises: 0011_managed_roles_and_media
"""

import sqlalchemy as sa

from alembic import op

revision = "0012_analysis_item_accounts"
down_revision = "0011_managed_roles_and_media"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("analysis_items")}
    if "account_id" not in columns:
        op.add_column(
            "analysis_items",
            sa.Column("account_id", sa.String(length=36), nullable=True),
        )
    indexes = {index["name"] for index in inspector.get_indexes("analysis_items")}
    if "ix_analysis_items_account_id" not in indexes:
        op.create_index("ix_analysis_items_account_id", "analysis_items", ["account_id"])
    op.execute(
        sa.text(
            "UPDATE analysis_items SET account_id = "
            "(SELECT account_id FROM analysis_runs WHERE analysis_runs.id = analysis_items.run_id) "
            "WHERE account_id IS NULL"
        )
    )


def downgrade() -> None:
    op.drop_index("ix_analysis_items_account_id", table_name="analysis_items")
    op.drop_column("analysis_items", "account_id")
