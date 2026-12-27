from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.db import SessionLocal, init_db
from app.models import (
    AgentCheckpoint,
    AgentMessage,
    AgentRun,
    AgentThread,
    AuditLog,
    Role,
    Task,
    User,
    UserRole,
)
from app.routers.agent import (
    confirm_run,
    create_message,
    create_thread,
    get_thread,
    resume_run,
    run_events,
)
from app.schemas import AgentMessageCreate, AgentRunAction, AgentThreadCreate


@pytest.mark.asyncio
async def test_agent_thread_message_run_and_checkpoint_lifecycle() -> None:
    await init_db()
    email = f"agent-memory-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Agent memory")
        session.add(user)
        await session.flush()
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        session.add(UserRole(user_id=user.id, role_id=role.id))
        await session.commit()

        thread = await create_thread(AgentThreadCreate(title="Post planning"), session, user)
        assert thread.account_scope == []
        run = await create_message(thread.id, AgentMessageCreate(content="create post"), session, user)
        assert run.status == "pending_approval"
        assert run.plan["dry_run"] is True

        detail = await get_thread(thread.id, session, user)
        assert len(detail["messages"]) == 2
        assert len(detail["runs"]) == 1
        events = await run_events(run.id, session, user)
        assert events[0].node == "validate_plan"

        confirmed = await confirm_run(run.id, AgentRunAction(note="Reviewed"), session, user)
        assert confirmed.status == "confirmed"
        assert len(confirmed.task_ids) == 1
        created_task = await session.get(Task, confirmed.task_ids[0])
        assert created_task is not None and created_task.status == "pending"
        resumed = await resume_run(run.id, AgentRunAction(note="Continue"), session, user)
        assert resumed.status == "resumed"
        await session.refresh(created_task)
        assert created_task.scheduled_at is not None
        assert resumed.usage["resume"]["scheduled_task_ids"] == [created_task.id]
        checkpoint = (
            await session.scalar(
                select(AgentCheckpoint)
                .where(AgentCheckpoint.run_id == run.id, AgentCheckpoint.node == "resumed")
                .order_by(AgentCheckpoint.created_at.desc())
            )
        )
        assert checkpoint is not None
        assert checkpoint.state_ref["scheduled_task_ids"] == [created_task.id]

        await session.execute(delete(AgentCheckpoint).where(AgentCheckpoint.run_id == run.id))
        await session.execute(delete(AgentMessage).where(AgentMessage.thread_id == thread.id))
        await session.execute(delete(Task).where(Task.id.in_(confirmed.task_ids)))
        await session.execute(delete(AgentRun).where(AgentRun.id == run.id))
        await session.execute(delete(AgentThread).where(AgentThread.id == thread.id))
        await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()
