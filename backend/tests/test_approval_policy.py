from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.core.statuses import ApprovalStatus, TaskStatus
from app.db import SessionLocal, init_db
from app.models import ApprovalRequest, Task, User
from app.routers.tasks import create_task, dispatch_task
from app.schemas import TaskCreate


@pytest.mark.asyncio
async def test_live_task_creation_and_dispatch_require_persisted_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.tasks.settings.global_dry_run", False)
    monkeypatch.setattr("app.routers.tasks.settings.global_write_enabled", True)
    email = f"approval-policy-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Approval policy")
        session.add(user)
        await session.flush()

        task = await create_task(TaskCreate(type="x.post.publish"), session, user)
        assert task.status == TaskStatus.PENDING_APPROVAL
        approval = await session.scalar(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id))
        assert approval is not None and approval.status == ApprovalStatus.PENDING

        with pytest.raises(HTTPException) as error:
            await dispatch_task(task.id, session, user)
        assert error.value.status_code == 409

        approval.status = ApprovalStatus.APPROVED
        approval.reviewer_id = user.id
        task.status = TaskStatus.APPROVED
        await session.commit()

        class FakeRedis:
            def ping(self):
                return True

            def get(self, key):
                return None

        class FakeQueued:
            id = "approval-policy-celery"

        monkeypatch.setattr("app.routers.tasks.Redis.from_url", lambda *args, **kwargs: FakeRedis())
        monkeypatch.setattr("app.routers.tasks.execute_tool.delay", lambda *args: FakeQueued())
        dispatched = await dispatch_task(task.id, session, user)
        assert dispatched.status == TaskStatus.QUEUED

        await session.execute(delete(ApprovalRequest).where(ApprovalRequest.task_id == task.id))
        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()
