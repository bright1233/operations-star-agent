from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.core.security import hash_password
from app.core.statuses import TaskStatus
from app.db import SessionLocal, init_db
from app.models import ApprovalRequest, AuditLog, Role, Task, User, UserRole
from app.routers.tasks import cancel_task, dispatch_task, list_tasks, retry_task
from app.schemas import TaskRead
from app.services import task_control


@pytest.mark.asyncio
async def test_failed_task_retry_resets_state_and_increments_count() -> None:
    await init_db()
    email = f"retry-{uuid4()}@example.com"
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=email, password_hash=hash_password("retry-password"), display_name="Retry test")
        task = Task(
            type="x.competitor.analyze",
            status=TaskStatus.FAILED,
            created_by=user.id,
            target_accounts=[],
            params={"error": "temporary"},
            dry_run=True,
            retry_count=0,
            last_error="temporary failure",
        )
        session.add(user)
        await session.flush()
        task.created_by = user.id
        session.add_all([task, UserRole(user_id=user.id, role_id=role.id)])
        await session.flush()

        retried = await retry_task(task.id, session, user)
        assert retried.status == TaskStatus.PENDING
        assert retried.retry_count == 1
        assert retried.last_error is None
        TaskRead.model_validate(retried)
        audit = await session.scalar(
            select(AuditLog).where(AuditLog.action == "task.retried", AuditLog.resource_id == task.id)
        )
        assert audit is not None

        with pytest.raises(HTTPException) as error:
            await retry_task(task.id, session, user)
        assert error.value.status_code == 409

        await session.execute(delete(AuditLog).where(AuditLog.id == audit.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_cancel_is_terminal_and_idempotently_rejected_afterwards() -> None:
    await init_db()
    email = f"cancel-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash=hash_password("cancel-password"), display_name="Cancel test")
        session.add(user)
        await session.flush()
        task = Task(type="x.competitor.analyze", status=TaskStatus.PENDING, created_by=user.id, params={}, dry_run=True)
        session.add(task)
        await session.flush()

        cancelled = await cancel_task(task.id, session, user)
        assert cancelled.status == TaskStatus.CANCELLED
        with pytest.raises(HTTPException) as error:
            await cancel_task(task.id, session, user)
        assert error.value.status_code == 409

        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_cancel_runs_shared_runtime_cleanup(monkeypatch) -> None:
    await init_db()
    email = f"cancel-runtime-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Cancel runtime test")
        session.add(user)
        await session.flush()
        task = Task(
            type="x.post.publish",
            status=TaskStatus.RUNNING,
            created_by=user.id,
            params={"celery_task_id": "celery-runtime-test"},
            dry_run=False,
        )
        session.add(task)
        await session.flush()
        calls: list[str] = []

        def fake_cleanup(item):
            calls.append(item.id)
            return {"celery_revoked": True, "processes_terminated": 1, "external_task_abandoned": True}

        monkeypatch.setattr("app.routers.tasks.cancel_task_runtime", fake_cleanup)
        cancelled = await cancel_task(task.id, session, user)
        assert cancelled.status == TaskStatus.CANCELLED
        assert calls == [task.id]
        audit = await session.scalar(
            select(AuditLog).where(AuditLog.action == "task.cancelled", AuditLog.resource_id == task.id)
        )
        assert audit is not None
        assert audit.metadata_json["processes_terminated"] == 1

        await session.execute(delete(AuditLog).where(AuditLog.resource_id == task.id))
        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


def test_cancel_runtime_checks_web_task_directory(tmp_path, monkeypatch) -> None:
    task_id = "web-reply-runtime-test"
    web_root = tmp_path / "web"
    legacy_root = tmp_path / "legacy"
    web_task_dir = web_root / "tasks" / task_id
    web_task_dir.mkdir(parents=True)
    (web_task_dir / "reply_process.pid").write_text("1234", encoding="utf-8")
    monkeypatch.setattr(task_control.settings, "web_runtime_root", str(web_root))
    monkeypatch.setattr(task_control.settings, "media_root", str(legacy_root / "media"))
    monkeypatch.setattr(task_control.celery_app.control, "revoke", lambda *args, **kwargs: None)
    terminated: list[str] = []
    monkeypatch.setattr(task_control, "_terminate_pid_file", lambda path: terminated.append(str(path)) or True)

    task = Task(id=task_id, type="x.reply.draft", params={})
    result = task_control.cancel_task_runtime(task)

    assert result["processes_terminated"] == 1
    assert terminated == [str(web_task_dir / "reply_process.pid")]


@pytest.mark.asyncio
async def test_list_tasks_hides_operations_test_records_by_default() -> None:
    await init_db()
    email = f"task-list-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Task list test")
        session.add(user)
        await session.flush()
        formal = Task(type="x.post.publish", status=TaskStatus.SUCCESS, created_by=user.id, params={}, dry_run=False)
        test_task = Task(
            type="x.post.publish",
            status=TaskStatus.FAILED,
            created_by=user.id,
            params={"exclude_from_operations_stats": True},
            dry_run=False,
        )
        session.add_all([formal, test_task])
        await session.commit()

        visible = await list_tasks(session, user)
        assert formal.id in {item.id for item in visible}
        assert test_task.id not in {item.id for item in visible}
        all_tasks = await list_tasks(session, user, include_test=True)
        assert test_task.id in {item.id for item in all_tasks}

        await session.execute(delete(Task).where(Task.id.in_([formal.id, test_task.id])))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_dispatch_preserves_approved_state_for_worker(monkeypatch) -> None:
    await init_db()
    email = f"dispatch-approved-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Dispatch test")
        session.add(user)
        await session.flush()
        task = Task(
            type="x.post.publish",
            status=TaskStatus.APPROVED,
            created_by=user.id,
            target_accounts=[],
            params={"content": "reviewed"},
            dry_run=False,
        )
        session.add(task)
        await session.flush()
        session.add(ApprovalRequest(task_id=task.id, status="approved", reviewer_id=user.id))
        await session.commit()

        class FakeRedis:
            def ping(self):
                return True

            def get(self, key):
                return None

        class FakeQueued:
            id = "celery-approved-test"

        captured: dict = {}

        def fake_delay(*args):
            captured["args"] = args
            return FakeQueued()

        monkeypatch.setattr("app.routers.tasks.Redis.from_url", lambda *args, **kwargs: FakeRedis())
        monkeypatch.setattr("app.routers.tasks.execute_tool.delay", fake_delay)
        monkeypatch.setattr("app.routers.tasks.settings.global_dry_run", False)
        monkeypatch.setattr("app.routers.tasks.settings.global_write_enabled", True)

        dispatched = await dispatch_task(task.id, session, user)
        assert dispatched.status == TaskStatus.QUEUED
        assert captured["args"][2]["approved"] is True
        assert dispatched.params["celery_task_id"] == "celery-approved-test"

        await session.execute(delete(ApprovalRequest).where(ApprovalRequest.task_id == task.id))
        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()
