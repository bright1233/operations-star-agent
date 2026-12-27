from collections.abc import AsyncGenerator
from pathlib import Path

from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings


class Base(DeclarativeBase):
    pass


if settings.database_url.startswith("sqlite"):
    Path("data").mkdir(parents=True, exist_ok=True)

engine = create_async_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    # Development convenience. Production must run Alembic before the API
    # starts; create_all would hide missing migrations and produce drift.
    from app import models  # noqa: F401

    if settings.app_env.lower() == "production":
        async with engine.connect() as connection:
            tables = await connection.run_sync(lambda sync_connection: set(inspect(sync_connection).get_table_names()))
        if "alembic_version" not in tables:
            raise RuntimeError("Production database is not migrated. Run 'alembic upgrade head' before starting the API.")
    else:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.run_sync(_ensure_compatibility_columns)
    await seed_default_roles()
    await backfill_role_regions()
    await archive_scheduler_duplicates()


def _ensure_compatibility_columns(connection) -> None:
    """Keep the development SQLite database usable before Alembic is run."""
    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    if "tasks" in tables:
        columns = {column["name"] for column in inspector.get_columns("tasks")}
        if "scheduled_at" not in columns:
            connection.execute(text("ALTER TABLE tasks ADD COLUMN scheduled_at DATETIME"))
        task_agent_columns = {
            "managed_role_id": "VARCHAR(36)",
            "schedule_timezone": "VARCHAR(80) NOT NULL DEFAULT ''",
            "pause_reason": "VARCHAR(500) NOT NULL DEFAULT ''",
            "paused_at": "DATETIME",
            "paused_by": "VARCHAR(36)",
            "preflight_snapshot": "JSON",
            "execution_token": "VARCHAR(64)",
            "execution_attempt": "INTEGER NOT NULL DEFAULT 0",
            "execution_lease_expires_at": "DATETIME",
            "last_heartbeat_at": "DATETIME",
            "permission_snapshot": "JSON NOT NULL DEFAULT '{}'",
            "permission_version": "INTEGER NOT NULL DEFAULT 0",
        }
        for column_name, column_type in task_agent_columns.items():
            if column_name not in columns:
                connection.execute(text(f"ALTER TABLE tasks ADD COLUMN {column_name} {column_type}"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_tasks_managed_role_id ON tasks (managed_role_id)"))
    if "users" in tables:
        user_columns = {column["name"] for column in inspector.get_columns("users")}
        if "token_version" not in user_columns:
            connection.execute(text("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0"))
    if "agent_memories" in tables:
        memory_columns = {column["name"] for column in inspector.get_columns("agent_memories")}
        memory_agent_columns = {
            "slot_key": "VARCHAR(80) NOT NULL DEFAULT ''",
            "normalized_key": "VARCHAR(160) NOT NULL DEFAULT ''",
            "status": "VARCHAR(20) NOT NULL DEFAULT 'confirmed'",
            "confidence": "FLOAT NOT NULL DEFAULT 0.5",
            "last_used_at": "DATETIME",
            "supersedes_id": "VARCHAR(36)",
        }
        for column_name, column_type in memory_agent_columns.items():
            if column_name not in memory_columns:
                connection.execute(text(f"ALTER TABLE agent_memories ADD COLUMN {column_name} {column_type}"))
        for index_name, column_name in (
            ("ix_agent_memories_slot_key", "slot_key"),
            ("ix_agent_memories_normalized_key", "normalized_key"),
            ("ix_agent_memories_status", "status"),
            ("ix_agent_memories_last_used_at", "last_used_at"),
            ("ix_agent_memories_supersedes_id", "supersedes_id"),
        ):
            connection.execute(text(f"CREATE INDEX IF NOT EXISTS {index_name} ON agent_memories ({column_name})"))
    if "task_templates" in tables:
        template_columns = {column["name"] for column in inspector.get_columns("task_templates")}
        template_agent_columns = {
            "managed_role_id": "VARCHAR(36)",
            "schedule_timezone": "VARCHAR(80) NOT NULL DEFAULT ''",
            "pause_reason": "VARCHAR(500) NOT NULL DEFAULT ''",
            "paused_at": "DATETIME",
            "paused_by": "VARCHAR(36)",
        }
        for column_name, column_type in template_agent_columns.items():
            if column_name not in template_columns:
                connection.execute(text(f"ALTER TABLE task_templates ADD COLUMN {column_name} {column_type}"))
        connection.execute(
            text("CREATE INDEX IF NOT EXISTS ix_task_templates_managed_role_id ON task_templates (managed_role_id)")
        )
    if "x_accounts" in tables:
        account_columns = {column["name"] for column in inspector.get_columns("x_accounts")}
        if "is_test" not in account_columns:
            connection.execute(
                text("ALTER TABLE x_accounts ADD COLUMN is_test BOOLEAN NOT NULL DEFAULT 0")
            )
        connection.execute(
            text("CREATE INDEX IF NOT EXISTS ix_x_accounts_is_test ON x_accounts (is_test)")
        )
    if "analysis_items" in inspector.get_table_names():
        analysis_columns = {column["name"] for column in inspector.get_columns("analysis_items")}
        if "account_id" not in analysis_columns:
            connection.execute(text("ALTER TABLE analysis_items ADD COLUMN account_id VARCHAR(36)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_analysis_items_account_id ON analysis_items (account_id)"))
        connection.execute(
            text(
                "UPDATE analysis_items SET account_id = "
                "(SELECT account_id FROM analysis_runs WHERE analysis_runs.id = analysis_items.run_id) "
                "WHERE account_id IS NULL"
            )
        )
    if "analysis_runs" in tables:
        analysis_columns = {column["name"] for column in inspector.get_columns("analysis_runs")}
        analysis_agent_columns = {
            "queued_at": "DATETIME",
            "dispatch_attempt": "INTEGER NOT NULL DEFAULT 0",
            "dispatch_lease_expires_at": "DATETIME",
            "celery_task_id": "VARCHAR(160)",
            "queue_name": "VARCHAR(32) NOT NULL DEFAULT 'browser'",
        }
        for column_name, column_type in analysis_agent_columns.items():
            if column_name not in analysis_columns:
                connection.execute(text(f"ALTER TABLE analysis_runs ADD COLUMN {column_name} {column_type}"))
        for index_name, column_name in (
            ("ix_analysis_runs_queued_at", "queued_at"),
            ("ix_analysis_runs_dispatch_lease_expires_at", "dispatch_lease_expires_at"),
            ("ix_analysis_runs_celery_task_id", "celery_task_id"),
        ):
            connection.execute(text(f"CREATE INDEX IF NOT EXISTS {index_name} ON analysis_runs ({column_name})"))
    if "agent_threads" in tables:
        thread_columns = {column["name"] for column in inspector.get_columns("agent_threads")}
        if "title_source" not in thread_columns:
            connection.execute(
                text("ALTER TABLE agent_threads ADD COLUMN title_source VARCHAR(20) NOT NULL DEFAULT 'default'")
            )
        if "title_locked" not in thread_columns:
            connection.execute(
                text("ALTER TABLE agent_threads ADD COLUMN title_locked BOOLEAN NOT NULL DEFAULT 0")
            )
        if "title_generated_at" not in thread_columns:
            connection.execute(text("ALTER TABLE agent_threads ADD COLUMN title_generated_at DATETIME"))
        if "context_json" not in thread_columns:
            connection.execute(text("ALTER TABLE agent_threads ADD COLUMN context_json JSON NOT NULL DEFAULT '{}'"))


async def seed_default_roles() -> None:
    from app.models import Permission, Role, RolePermission

    defaults = {
        "admin": "System administrator",
        "ops_manager": "Operations manager",
        "operator": "Operations staff",
        "reviewer": "Approval reviewer",
        "analyst": "Read-only analyst",
    }
    permission_defaults = {
        "task.execute": "Execute approved operational tasks",
        "content.publish": "Publish approved content",
        "content.reply": "Publish approved replies",
        "engagement.run": "Run approved engagement tasks",
        "analytics.read": "Read operational analytics",
    }
    role_permissions = {
        "admin": set(permission_defaults),
        "ops_manager": set(permission_defaults),
        "operator": set(permission_defaults),
        "reviewer": {"content.publish", "content.reply", "engagement.run", "analytics.read"},
        "analyst": {"analytics.read"},
    }
    async with SessionLocal() as session:
        existing = set(await session.scalars(select(Role.name)))
        for name, description in defaults.items():
            if name not in existing:
                session.add(Role(name=name, description=description))
        await session.commit()
        permission_rows = {str(item.code): item for item in (await session.scalars(select(Permission))).all()}
        for code, description in permission_defaults.items():
            if code not in permission_rows:
                permission_rows[code] = Permission(code=code, description=description)
                session.add(permission_rows[code])
        await session.flush()
        role_rows = {str(item.name): item for item in (await session.scalars(select(Role))).all()}
        existing_links = {
            (str(item.role_id), str(item.permission_id))
            for item in (await session.scalars(select(RolePermission))).all()
        }
        for role_name, permission_codes in role_permissions.items():
            role = role_rows.get(role_name)
            if role is None:
                continue
            for code in permission_codes:
                permission = permission_rows.get(code)
                if permission is None or (str(role.id), str(permission.id)) in existing_links:
                    continue
                session.add(RolePermission(role_id=role.id, permission_id=permission.id))
        await session.commit()


async def archive_scheduler_duplicates() -> None:
    from app.services.task_scheduling import archive_duplicate_dispatch_failures

    async with SessionLocal() as session:
        archived = await archive_duplicate_dispatch_failures(session)
        if archived:
            await session.commit()


async def backfill_role_regions() -> None:
    from app.services.role_region import backfill_managed_role_regions

    async with SessionLocal() as session:
        updated = await backfill_managed_role_regions(session)
        if updated:
            await session.commit()
