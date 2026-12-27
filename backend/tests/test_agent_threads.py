from uuid import uuid4

import pytest
from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.models import AgentCheckpoint, AgentMessage, AgentRun, AgentThread, Role, User, UserRole
from app.routers.agent import create_thread, delete_thread, rename_thread
from app.schemas import AgentThreadCreate, AgentThreadUpdate


@pytest.mark.asyncio
async def test_agent_thread_can_be_renamed_and_deleted() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = User(email=f"agent-thread-{uuid4()}@example.com", password_hash="test", display_name="Agent thread")
        session.add(user)
        await session.flush()
        admin_role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert admin_role is not None
        session.add(UserRole(user_id=user.id, role_id=admin_role.id))
        await session.commit()

        thread = await create_thread(AgentThreadCreate(title="原始会话"), session, user)
        run = AgentRun(thread_id=thread.id, prompt_version="v1", model="rules", plan={}, status="completed", usage={})
        session.add_all([AgentMessage(thread_id=thread.id, role="user", content="你好"), run])
        await session.flush()
        session.add(AgentCheckpoint(run_id=run.id, node="complete", state_ref={"ok": True}))
        await session.commit()

        renamed = await rename_thread(thread.id, AgentThreadUpdate(title="重命名后的会话"), session, user)
        assert renamed.title == "重命名后的会话"

        await delete_thread(thread.id, session, user)
        assert await session.get(AgentThread, thread.id) is None
        assert await session.scalar(select(AgentMessage).where(AgentMessage.thread_id == thread.id)) is None
        assert await session.scalar(select(AgentRun).where(AgentRun.thread_id == thread.id)) is None
