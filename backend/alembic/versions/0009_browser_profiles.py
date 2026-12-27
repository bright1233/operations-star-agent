"""Add controlled browser runtime profiles and health events."""

import sqlalchemy as sa
from alembic import op

revision = "0009_browser_profiles"
down_revision = "0008_agent_run_task_ids"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Early local installations used Base.metadata.create_all before Alembic was
    # introduced, so this table can legitimately predate its migration stamp.
    if sa.inspect(op.get_bind()).has_table("browser_profiles"):
        return
    op.create_table(
        "browser_profiles",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default="bitbrowser"),
        sa.Column("name", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("profile_id", sa.String(length=160), nullable=False),
        sa.Column("cdp_endpoint", sa.String(length=255), nullable=True),
        sa.Column("api_base_url", sa.String(length=255), nullable=True),
        sa.Column("runtime_dir_ref", sa.String(length=255), nullable=True),
        sa.Column("proxy_ref", sa.String(length=255), nullable=True),
        sa.Column("account_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("max_concurrency", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("lock_ttl_seconds", sa.Integer(), nullable=False, server_default="1800"),
        sa.Column("tool_version", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("metadata_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_health_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_health_message", sa.String(length=500), nullable=False, server_default=""),
        sa.ForeignKeyConstraint(["account_id"], ["x_accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("account_id"),
        sa.UniqueConstraint("provider", "profile_id", name="uq_browser_profile_provider_id"),
    )
    op.create_index("ix_browser_profiles_provider", "browser_profiles", ["provider"])
    op.create_index("ix_browser_profiles_profile_id", "browser_profiles", ["profile_id"])
    op.create_index("ix_browser_profiles_account_id", "browser_profiles", ["account_id"])
    op.create_index("ix_browser_profiles_status", "browser_profiles", ["status"])
    op.create_index("ix_browser_profiles_created_by", "browser_profiles", ["created_by"])

    op.create_table(
        "browser_profile_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("profile_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="info"),
        sa.Column("message", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["profile_id"], ["browser_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_browser_profile_events_profile_id", "browser_profile_events", ["profile_id"])
    op.create_index("ix_browser_profile_events_event_type", "browser_profile_events", ["event_type"])
    op.create_index("ix_browser_profile_events_created_by", "browser_profile_events", ["created_by"])
    op.create_index("ix_browser_profile_events_created_at", "browser_profile_events", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_browser_profile_events_created_at", table_name="browser_profile_events")
    op.drop_index("ix_browser_profile_events_created_by", table_name="browser_profile_events")
    op.drop_index("ix_browser_profile_events_event_type", table_name="browser_profile_events")
    op.drop_index("ix_browser_profile_events_profile_id", table_name="browser_profile_events")
    op.drop_table("browser_profile_events")
    op.drop_index("ix_browser_profiles_created_by", table_name="browser_profiles")
    op.drop_index("ix_browser_profiles_status", table_name="browser_profiles")
    op.drop_index("ix_browser_profiles_account_id", table_name="browser_profiles")
    op.drop_index("ix_browser_profiles_profile_id", table_name="browser_profiles")
    op.drop_index("ix_browser_profiles_provider", table_name="browser_profiles")
    op.drop_table("browser_profiles")
