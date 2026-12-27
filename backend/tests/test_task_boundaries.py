from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.db import SessionLocal, init_db
from app.models import AuditLog, Role, User, UserRole
from app.routers.tasks import create_task
from app.schemas import TaskCreate


@pytest.mark.asyncio
async def test_task_center_rejects_analysis_and_internal_tool_types() -> None:
    await init_db()
    email = f"task-boundary-{uuid4()}@example.com"
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=email, password_hash="test", display_name="Task boundary")
        session.add(user)
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        await session.commit()

        with pytest.raises(HTTPException) as error:
            await create_task(TaskCreate(type="x.competitor.analyze"), session, user)
        assert error.value.status_code == 422
        assert "Task center supports" in str(error.value.detail)

        with pytest.raises(HTTPException) as error:
            await create_task(TaskCreate(type="x.reply.publish"), session, user)
        assert error.value.status_code == 422

        await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()
