from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.core.statuses import TaskStatus
from app.db import SessionLocal, init_db
from app.models import ApprovalRequest, AuditLog, Role, Task, TaskTemplate, User, UserRole
from app.routers.tasks import pause_task_endpoint
from app.schemas import TaskPauseAction
from app.services.task_pause import (
    PauseNotAllowed,
    pause_task,
    pause_template,
    resume_task,
    resume_template,
)
from app.worker.tasks import _task_skip_reason


async def _seed_user(session, *, email_domain="pause"):
    user = User(email=f"{email_domain}-{uuid4()}@example.com", password_hash="test", display_name="Pause Op")
    session.add(user)
    await session.flush()
    admin = await session.scalar(select(Role).where(Role.name == "admin"))
    session.add(UserRole(user_id=user.id, role_id=admin.id))
    return user


def _task(user, *, status=TaskStatus.PENDING, type_="x.reply.draft", scheduled_at=None, params=None):
    return Task(
        type=type_,
        status=status,
        created_by=user.id,
        target_accounts=[],
        params=params or {},
        dry_run=True,
        scheduled_at=scheduled_at,
    )


async def _purge(session, *users) -> None:
    """Remove seeded rows; later suites count global tasks and templates."""
    user_ids = [user.id for user in users]
    if not user_ids:
        return
    tasks = select(Task.id).where(Task.created_by.in_(user_ids))
    await session.execute(delete(ApprovalRequest).where(ApprovalRequest.task_id.in_(tasks)))
    await session.execute(delete(Task).where(Task.created_by.in_(user_ids)))
    await session.execute(delete(TaskTemplate).where(TaskTemplate.created_by.in_(user_ids)))
    await session.execute(delete(AuditLog).where(AuditLog.actor_id.in_(user_ids)))
    await session.execute(delete(UserRole).where(UserRole.user_id.in_(user_ids)))
    await session.execute(delete(User).where(User.id.in_(user_ids)))
    await session.commit()


@pytest.mark.asyncio
async def test_pending_task_pauses_and_resumes_with_original_slot() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await _seed_user(session)
        original_slot = datetime.now(UTC) + timedelta(hours=2)
        task = _task(user, scheduled_at=original_slot)
        session.add(task)
        await session.commit()

        paused = await pause_task(session, task, user, reason="等素材")
        assert paused.status == TaskStatus.PAUSED
        assert paused.pause_reason == "等素材"
        assert paused.paused_by == user.id
        assert paused.paused_at is not None

        resumed = await resume_task(session, paused, user)
        assert resumed.status == TaskStatus.PENDING
        assert resumed.pause_reason == ""
        assert resumed.paused_at is None
        slot = resumed.scheduled_at
        if slot.tzinfo is None:
            slot = slot.replace(tzinfo=UTC)
        assert slot == original_slot.replace(tzinfo=UTC)
        await _purge(session, user)


@pytest.mark.asyncio
async def test_paused_awaiting_approval_resumes_to_pending_approval() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await _seed_user(session)
        task = _task(user, status=TaskStatus.PENDING_APPROVAL, type_="x.post.publish")
        session.add(task)
        await session.flush()
        session.add(ApprovalRequest(task_id=task.id, status="pending"))
        await session.commit()

        paused = await pause_task(session, task, user, reason="审批期间暂停")
        assert paused.status == TaskStatus.PAUSED
        resumed = await resume_task(session, paused, user)
        assert resumed.status == TaskStatus.PENDING_APPROVAL
        await _purge(session, user)


@pytest.mark.asyncio
async def test_running_task_cannot_pause() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await _seed_user(session)
        task = _task(user, status=TaskStatus.RUNNING)
        session.add(task)
        await session.commit()
        with pytest.raises(PauseNotAllowed):
            await pause_task(session, task, user, reason="太晚了")
        await _purge(session, user)


@pytest.mark.asyncio
async def test_queued_pause_revokes_celery_message(monkeypatch) -> None:
    await init_db()
    revoked = []
    from app.worker.celery_app import celery_app

    monkeypatch.setattr(
        celery_app.control, "revoke", lambda task_id, **kwargs: revoked.append(task_id)
    )
    async with SessionLocal() as session:
        user = await _seed_user(session)
        task = _task(
            user,
            status=TaskStatus.QUEUED,
            params={"celery_task_id": "celery-queued-1"},
        )
        session.add(task)
        await session.commit()

        paused = await pause_task(session, task, user, reason="先撤回队列")
        assert paused.status == TaskStatus.PAUSED
        assert revoked == ["celery-queued-1"]
        await _purge(session, user)


@pytest.mark.asyncio
async def test_publish_stage_pause_is_blocked(monkeypatch) -> None:
    await init_db()
    def _publishing(_task_id):
        return {"runtime_status": "publishing"}

    monkeypatch.setattr("app.routers.tasks._read_post_progress", _publishing)
    async with SessionLocal() as session:
        user = await _seed_user(session)
        task = _task(user, status=TaskStatus.RUNNING, type_="x.post.publish")
        session.add(task)
        await session.commit()
        with pytest.raises(HTTPException) as blocked:
            await pause_task_endpoint(task.id, TaskPauseAction(reason="发布中"), session, user)
        assert blocked.value.status_code == 409
        assert "发布" in str(blocked.value.detail)
        await _purge(session, user)


@pytest.mark.asyncio
async def test_worker_reports_paused_task_as_skipped() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await _seed_user(session)
        paused = _task(user, status=TaskStatus.PAUSED)
        normal = _task(user, status=TaskStatus.PENDING)
        session.add_all([paused, normal])
        await session.commit()
        paused_id, normal_id = paused.id, normal.id

    skip = await _task_skip_reason(paused_id)
    assert skip == {"success": False, "error_code": "TASK_PAUSED", "message": "Task was paused before execution"}
    assert await _task_skip_reason(normal_id) is None

    async with SessionLocal() as session:
        await _purge(session, user)


@pytest.mark.asyncio
async def test_template_pause_keeps_plan_metadata() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await _seed_user(session)
        future = datetime.now(UTC) + timedelta(days=1)
        template = TaskTemplate(
            name="每日发帖",
            type="x.post.publish",
            created_by=user.id,
            target_accounts=[],
            params={},
            dry_run=True,
            schedule_type="daily",
            schedule_config={"time": "22:00"},
            schedule_timezone="America/New_York",
            next_run_at=future,
            enabled=True,
        )
        session.add(template)
        await session.commit()

        paused = await pause_template(session, template, user, reason="假日暂停")
        assert paused.enabled is False
        assert paused.next_run_at == future  # plan preserved, not cleared
        assert paused.pause_reason == "假日暂停"

        resumed = await resume_template(session, paused, user)
        assert resumed.enabled is True
        assert resumed.next_run_at == future  # future slot unchanged on resume
        await _purge(session, user)


@pytest.mark.asyncio
async def test_template_resume_advances_stale_next_run() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await _seed_user(session)
        stale = datetime.now(UTC) - timedelta(days=2)
        template = TaskTemplate(
            name="每日互动",
            type="x.engagement.run",
            created_by=user.id,
            target_accounts=[],
            params={},
            dry_run=True,
            schedule_type="daily",
            schedule_config={"time": "09:00"},
            schedule_timezone="Asia/Shanghai",
            next_run_at=stale,
            enabled=True,
        )
        session.add(template)
        await session.commit()

        paused = await pause_template(session, template, user)
        resumed = await resume_template(session, paused, user)
        assert resumed.enabled is True
        assert resumed.next_run_at is not None
        next_run = resumed.next_run_at
        if next_run.tzinfo is None:
            next_run = next_run.replace(tzinfo=UTC)
        assert next_run > datetime.now(UTC)
        await session.commit()  # persist the advanced schedule, then clean up
        await _purge(session, user)


def _fake_redis(monkeypatch) -> None:
    from app.services import scheduler as scheduler_module

    class _RedisStub:
        @classmethod
        def from_url(cls, *args, **kwargs):
            return SimpleNamespace(ping=lambda: True)

    monkeypatch.setattr(scheduler_module, "Redis", _RedisStub)


def _fake_execute_tool(monkeypatch, dispatched: list) -> None:
    from app.services import scheduler as scheduler_module

    class _DelayStub:
        @staticmethod
        def delay(task_type, params, context):
            dispatched.append({"task_type": task_type, "task_id": context.get("task_id"), "approved": context.get("approved")})
            return SimpleNamespace(id=f"celery-{len(dispatched)}")

    monkeypatch.setattr(scheduler_module, "execute_tool", _DelayStub)


@pytest.mark.asyncio
async def test_scheduler_dispatches_approved_and_pending_tasks(monkeypatch) -> None:
    await init_db()
    from app.services.scheduler import SchedulerCoordinator

    dispatched: list[dict] = []
    _fake_redis(monkeypatch)
    _fake_execute_tool(monkeypatch, dispatched)
    due = datetime.now(UTC) - timedelta(minutes=5)

    async with SessionLocal() as session:
        user = await _seed_user(session, email_domain="dispatch")
        approved_post = _task(user, status=TaskStatus.APPROVED, type_="x.post.publish", scheduled_at=due, params={"content": "hello"})
        approved_post.dry_run = False
        pending_draft = _task(user, status=TaskStatus.PENDING, type_="x.reply.draft", scheduled_at=due)
        awaiting = _task(user, status=TaskStatus.PENDING_APPROVAL, type_="x.post.publish", scheduled_at=due)
        awaiting.dry_run = False
        paused_task = _task(user, status=TaskStatus.PAUSED, type_="x.engagement.run", scheduled_at=due)
        cancelled = _task(user, status=TaskStatus.CANCELLED, type_="x.engagement.run", scheduled_at=due)
        session.add_all([approved_post, pending_draft, awaiting, paused_task, cancelled])
        await session.flush()
        session.add(ApprovalRequest(task_id=approved_post.id, status="approved", reviewer_id=user.id))
        session.add(ApprovalRequest(task_id=awaiting.id, status="pending"))
        await session.commit()
        ids = {
            "approved": approved_post.id,
            "pending": pending_draft.id,
            "awaiting": awaiting.id,
            "paused": paused_task.id,
            "cancelled": cancelled.id,
        }

    await SchedulerCoordinator().dispatch_due()

    async with SessionLocal() as session:
        for name, expected in (("approved", TaskStatus.QUEUED), ("pending", TaskStatus.QUEUED)):
            task = await session.get(Task, ids[name])
            assert task.status == expected, name
            assert (task.params or {}).get("celery_task_id"), name
        for name in ("awaiting", "paused", "cancelled"):
            task = await session.get(Task, ids[name])
            assert task.status != TaskStatus.QUEUED, name
    dispatched_ids = {item["task_id"] for item in dispatched}
    assert ids["approved"] in dispatched_ids
    assert ids["pending"] in dispatched_ids
    assert ids["awaiting"] not in dispatched_ids
    assert ids["paused"] not in dispatched_ids
    assert ids["cancelled"] not in dispatched_ids

    async with SessionLocal() as session:
        await _purge(session, user)
