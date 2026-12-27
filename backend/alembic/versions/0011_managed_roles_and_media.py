"""Add independently synchronized roles and media assets.

Revision ID: 0011_managed_roles_and_media
Revises: 0010_task_templates
"""

import sqlalchemy as sa

from alembic import op

revision = "0011_managed_roles_and_media"
down_revision = "0010_task_templates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("managed_roles"):
        op.create_table(
            "managed_roles",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("role_id", sa.String(length=160), nullable=False),
            sa.Column("name", sa.String(length=160), nullable=False),
            sa.Column("profile_id", sa.String(length=160), nullable=False),
            sa.Column("account_id", sa.String(length=36), sa.ForeignKey("x_accounts.id", ondelete="SET NULL"), unique=True),
            sa.Column("x_account", sa.String(length=160), nullable=False, server_default=""),
            sa.Column("language", sa.String(length=40), nullable=False, server_default="en"),
            sa.Column("region", sa.String(length=80), nullable=False, server_default=""),
            sa.Column("persona", sa.String(length=4000), nullable=False, server_default=""),
            sa.Column("sync_status", sa.String(length=32), nullable=False, server_default="catalog_ready"),
            sa.Column("source_metadata", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("synced_at", sa.DateTime(timezone=True)),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_managed_roles_role_id", "managed_roles", ["role_id"], unique=True)
        op.create_index("ix_managed_roles_profile_id", "managed_roles", ["profile_id"], unique=True)
        op.create_index("ix_managed_roles_name", "managed_roles", ["name"])
        op.create_index("ix_managed_roles_sync_status", "managed_roles", ["sync_status"])
    if not inspector.has_table("role_media_assets"):
        op.create_table(
            "role_media_assets",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("role_id", sa.String(length=36), sa.ForeignKey("managed_roles.id", ondelete="CASCADE"), nullable=False),
            sa.Column("source_type", sa.String(length=16), nullable=False),
            sa.Column("source_id", sa.String(length=160), nullable=False),
            sa.Column("filename", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("local_path", sa.String(length=500), nullable=False, server_default=""),
            sa.Column("remote_url_hash", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("description", sa.String(length=8000), nullable=False, server_default=""),
            sa.Column("caption_text", sa.String(length=8000), nullable=False, server_default=""),
            sa.Column("prompt_summary", sa.String(length=8000), nullable=False, server_default=""),
            sa.Column("metadata_json", sa.JSON(), nullable=False),
            sa.Column("available", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("used", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("synced_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("role_id", "source_type", "source_id", name="uq_role_media_source"),
        )
        op.create_index("ix_role_media_assets_role_id", "role_media_assets", ["role_id"])
        op.create_index("ix_role_media_assets_source_type", "role_media_assets", ["source_type"])
        op.create_index("ix_role_media_assets_available", "role_media_assets", ["available"])
        op.create_index("ix_role_media_assets_used", "role_media_assets", ["used"])


def downgrade() -> None:
    op.drop_table("role_media_assets")
    op.drop_table("managed_roles")
