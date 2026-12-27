"""Exclude test accounts from operational query scopes."""

import sqlalchemy as sa

from alembic import op

revision = "0015_test_account_isolation"
down_revision = "0014_agent_thread_context"
branch_labels = None
depends_on = None


LEGACY_TEST_USERNAMES = (
    "report_demo",
    "browser_f8facb0a",
    "readonly_45d9931d",
    "readonly_7b2d03bb",
    "scope_a_069a8370",
    "scope_a_fef40441",
    "scope_b_b8507b0d",
    "scope_b_fee60549",
    "template_468427e5",
    "template_beat_bd77d0a8",
    "template_beat_ec749c90",
    "template_d3624a00",
)


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("x_accounts")}
    if "is_test" not in columns:
        op.add_column(
            "x_accounts",
            sa.Column("is_test", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("x_accounts")}
    if "ix_x_accounts_is_test" not in indexes:
        op.create_index("ix_x_accounts_is_test", "x_accounts", ["is_test"])

    accounts = sa.table(
        "x_accounts",
        sa.column("username", sa.String()),
        sa.column("is_test", sa.Boolean()),
    )
    op.execute(
        accounts.update()
        .where(accounts.c.username.in_(LEGACY_TEST_USERNAMES))
        .values(is_test=True)
    )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("x_accounts")}
    if "is_test" in columns:
        indexes = {index["name"] for index in sa.inspect(bind).get_indexes("x_accounts")}
        if "ix_x_accounts_is_test" in indexes:
            op.drop_index("ix_x_accounts_is_test", table_name="x_accounts")
        op.drop_column("x_accounts", "is_test")
