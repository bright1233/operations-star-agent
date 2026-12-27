from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.core.statuses import TaskStatus
from app.db import SessionLocal, init_db
from app.models import ApprovalRequest, AuditLog, Role, Task, TaskTemplate, User, UserRole, XAccount
from app.routers.task_templates import create_template, run_template, update_template
from app.schemas import TaskTemplateCreate, TaskTemplateUpdate
from app.services.task_scheduling import archive_duplicate_dispatch_failures
from app.worker.tasks import _dispatch_due_templates


@pytest.fixture(autouse=True)
def isolated_template_dispatch_lock(monkeypatch):
    handle = object()
    monkeypatch.setattr("app.worker.tasks.try_acquire_distributed_lock", lambda *args, **kwargs: handle)
    monkeypatch.setattr("app.worker.tasks.release_distributed_lock", lambda _handle: None)
    monkeypatch.setattr("app.routers.task_templates.try_acquire_distributed_lock", lambda *args, **kwargs: handle)
    monkeypatch.setattr("app.routers.task_templates.release_distributed_lock", lambda _handle: None)


@pytest.mark.asyncio
async def test_active_template_cannot_be_reconfigured_until_paused() -> None:
    await init_db()
    email = f"template-edit-{uuid4()}@example.com"
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=email, password_hash="test", display_name="Template edit")
        session.add(user)
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        template = TaskTemplate(
            name="活动回复模板",
            type="x.reply.draft",
            created_by=user.id,
            target_accounts=[],
            params={"daily_limit": 3},
            dry_run=False,
            schedule_type="daily",
            schedule_config={"time": "09:00"},
            enabled=True,
        )
        session.add(template)
        await session.commit()

        with pytest.raises(HTTPException) as error:
            await update_template(template.id, TaskTemplateUpdate(name="新的回复配置"), session, user)
        assert error.value.status_code == 409

        await session.delete(template)
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.delete(user)
        await session.commit()


@pytest.mark.asyncio
async def test_enabling_daily_template_waits_for_configured_time() -> None:
    await init_db()
    email = f"template-enable-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Template enable")
        session.add(user)
        await session.flush()
        local_target = datetime.now(ZoneInfo("Asia/Shanghai")) + timedelta(minutes=5)
        configured_time = local_target.strftime("%H:%M")
        template = TaskTemplate(
            name="启用定时任务",
            type="x.post.publish",
            created_by=user.id,
            target_accounts=[],
            params={},
            dry_run=False,
            schedule_type="daily",
            schedule_config={"time": configured_time},
            next_run_at=None,
            enabled=False,
        )
        session.add(template)
        await session.commit()

        updated = await update_template(
            template.id,
            TaskTemplateUpdate(enabled=True),
            session,
            user,
        )

        assert updated.next_run_at is not None
        next_local = updated.next_run_at.replace(tzinfo=UTC).astimezone(ZoneInfo("Asia/Shanghai"))
        assert next_local.strftime("%H:%M") == configured_time
        assert next_local > datetime.now(ZoneInfo("Asia/Shanghai"))

        await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
        await session.execute(delete(TaskTemplate).where(TaskTemplate.id == template.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_template_run_creates_live_standard_task() -> None:
    await init_db()
    email = f"template-run-{uuid4()}@example.com"
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=email, password_hash="test", display_name="Template run")
        account = XAccount(username=f"template_{uuid4().hex[:8]}")
        session.add_all([user, account])
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        await session.commit()

        template = await create_template(
            TaskTemplateCreate(
                name="每日发帖模板",
                type="x.post.publish",
                target_accounts=[account.id],
                params={"content_id": "content-1"},
                schedule_type="daily",
                schedule_config={"time": "09:30"},
            ),
            session,
            user,
        )
        task = await run_template(template.id, session, user)
        assert task.type == "x.post.publish"
        assert task.status == TaskStatus.PENDING_APPROVAL
        assert task.params["template_id"] == template.id
        assert task.dry_run is False
        approval = await session.scalar(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id))
        assert approval is not None and approval.status == "pending"

        await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
        await session.execute(delete(ApprovalRequest).where(ApprovalRequest.task_id == task.id))
        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(TaskTemplate).where(TaskTemplate.id == template.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()


@pytest.mark.asyncio
async def test_template_run_rejects_existing_active_task() -> None:
    await init_db()
    email = f"template-conflict-{uuid4()}@example.com"
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=email, password_hash="test", display_name="Template conflict")
        account = XAccount(username=f"template_conflict_{uuid4().hex[:8]}")
        session.add_all([user, account])
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        template = TaskTemplate(
            name="自动回复",
            type="x.reply.draft",
            created_by=user.id,
            target_accounts=[account.id],
            params={},
            dry_run=False,
            schedule_type="manual",
            enabled=True,
        )
        session.add(template)
        await session.flush()
        active = Task(
            type=template.type,
            status=TaskStatus.RUNNING,
            created_by=user.id,
            target_accounts=[account.id],
            params={"template_id": template.id},
            dry_run=False,
        )
        session.add(active)
        await session.commit()

        with pytest.raises(HTTPException) as error:
            await run_template(template.id, session, user)
        assert error.value.status_code == 409
        assert active.id in str(error.value.detail)

        await session.execute(delete(Task).where(Task.id == active.id))
        await session.execute(delete(TaskTemplate).where(TaskTemplate.id == template.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()


@pytest.mark.asyncio
async def test_beat_materializes_interval_template_once(monkeypatch) -> None:
    await init_db()
    email = f"template-beat-{uuid4()}@example.com"
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=email, password_hash="test", display_name="Template beat")
        account = XAccount(username=f"template_beat_{uuid4().hex[:8]}")
        session.add_all([user, account])
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        template = TaskTemplate(
            name="间隔浏览模板",
            type="x.engagement.run",
            created_by=user.id,
            target_accounts=[account.id],
            params={"sessions_per_day_min": 1, "sessions_per_day_max": 1},
            dry_run=True,
            schedule_type="interval",
            schedule_config={"interval_minutes": 30},
            next_run_at=datetime.now(UTC) - timedelta(minutes=1),
            enabled=True,
        )
        session.add(template)
        await session.commit()

        monkeypatch.setattr("app.worker.tasks.execute_tool.delay", lambda *args, **kwargs: SimpleNamespace(id="celery-template-test"))
        created = await _dispatch_due_templates(session)
        await session.commit()
        assert created == 1
        task = await session.scalar(select(Task).where(Task.params["template_id"].as_string() == template.id))
        assert task is not None
        assert task.status == TaskStatus.QUEUED
        await session.refresh(template)
        next_run_at = template.next_run_at.replace(tzinfo=UTC) if template.next_run_at and template.next_run_at.tzinfo is None else template.next_run_at
        assert next_run_at is not None and next_run_at > datetime.now(UTC)

        await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(TaskTemplate).where(TaskTemplate.id == template.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()


@pytest.mark.asyncio
async def test_due_template_skips_when_account_has_active_task(monkeypatch) -> None:
    await init_db()
    email = f"template-skip-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Template skip")
        account = XAccount(username=f"template_skip_{uuid4().hex[:8]}")
        session.add_all([user, account])
        await session.flush()
        template = TaskTemplate(
            name="定时自动回复",
            type="x.reply.draft",
            created_by=user.id,
            target_accounts=[account.id],
            params={},
            dry_run=False,
            schedule_type="daily",
            schedule_config={"time": "09:00"},
            next_run_at=datetime.now(UTC) - timedelta(minutes=1),
            enabled=True,
        )
        session.add(template)
        await session.flush()
        active = Task(
            type="x.engagement.run",
            status=TaskStatus.RUNNING,
            created_by=user.id,
            target_accounts=[account.id],
            params={},
            dry_run=False,
        )
        session.add(active)
        await session.commit()
        monkeypatch.setattr(
            "app.worker.tasks.execute_tool.delay",
            lambda *args, **kwargs: pytest.fail("conflicting task must not be queued"),
        )

        created = await _dispatch_due_templates(session)
        await session.commit()

        assert created == 0
        audit = await session.scalar(
            select(AuditLog).where(
                AuditLog.action == "task_template.dispatch_skipped",
                AuditLog.resource_id == template.id,
            )
        )
        assert audit is not None
        assert audit.metadata_json["active_task_id"] == active.id
        await session.refresh(template)
        assert template.next_run_at is not None

        await session.execute(delete(AuditLog).where(AuditLog.resource_id == template.id))
        await session.execute(delete(Task).where(Task.id == active.id))
        await session.execute(delete(TaskTemplate).where(TaskTemplate.id == template.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()


@pytest.mark.asyncio
async def test_duplicate_account_busy_failure_is_archived() -> None:
    await init_db()
    email = f"template-archive-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Template archive")
        account = XAccount(username=f"template_archive_{uuid4().hex[:8]}")
        session.add_all([user, account])
        await session.flush()
        template_id = str(uuid4())
        started_at = datetime.now(UTC)
        primary = Task(
            type="x.reply.draft",
            status=TaskStatus.RUNNING,
            created_by=user.id,
            target_accounts=[account.id],
            params={"template_id": template_id},
            dry_run=False,
            created_at=started_at,
        )
        duplicate = Task(
            type="x.reply.draft",
            status=TaskStatus.FAILED,
            created_by=user.id,
            target_accounts=[account.id],
            params={"template_id": template_id},
            dry_run=False,
            last_error=f"Account {account.id} is already running",
            created_at=started_at + timedelta(seconds=30),
        )
        session.add_all([primary, duplicate])
        await session.commit()

        archived = await archive_duplicate_dispatch_failures(session)
        await session.commit()

        assert archived == 1
        await session.refresh(duplicate)
        assert duplicate.status == TaskStatus.CANCELLED
        assert duplicate.params["exclude_from_operations_stats"] is True
        assert duplicate.params["history_classification"] == "scheduler_duplicate"
        assert duplicate.params["scheduler_duplicate_of"] == primary.id

        await session.execute(delete(AuditLog).where(AuditLog.resource_id == duplicate.id))
        await session.execute(delete(Task).where(Task.id.in_([primary.id, duplicate.id])))
        await session.execute(delete(User).where(User.id == user.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()


@pytest.mark.asyncio
async def test_live_template_materialization_waits_for_approval(monkeypatch) -> None:
    await init_db()
    email = f"template-live-{uuid4()}@example.com"
    async with SessionLocal() as session:
        monkeypatch.setattr("app.worker.tasks.settings.global_dry_run", False)
        monkeypatch.setattr("app.worker.tasks.settings.global_write_enabled", True)
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=email, password_hash="test", display_name="Template live")
        session.add(user)
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        template = TaskTemplate(
            name="待审核发帖模板",
            type="x.post.publish",
            created_by=user.id,
            target_accounts=[],
            params={"content_id": "content-approval"},
            dry_run=False,
            schedule_type="once",
            next_run_at=datetime.now(UTC) - timedelta(minutes=1),
            enabled=True,
        )
        session.add(template)
        await session.commit()

        monkeypatch.setattr("app.worker.tasks.execute_tool.delay", lambda *args, **kwargs: SimpleNamespace(id="unused"))
        created = await _dispatch_due_templates(session)
        await session.commit()
        assert created == 1
        task = await session.scalar(select(Task).where(Task.idempotency_key.like(f"template:{template.id}:%")))
        assert task is not None and task.status == TaskStatus.PENDING_APPROVAL
        approval = await session.scalar(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id))
        assert approval is not None and approval.status == "pending"
        await session.refresh(template)
        assert template.enabled is False

        await session.execute(delete(ApprovalRequest).where(ApprovalRequest.task_id == task.id))
        await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(TaskTemplate).where(TaskTemplate.id == template.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()
