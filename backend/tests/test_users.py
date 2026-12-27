from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.security import hash_password, verify_password
from app.db import SessionLocal, init_db
from app.models import AuditLog, Role, User, UserRole
from app.routers.users import reset_password
from app.schemas import UserPasswordReset


@pytest.mark.asyncio
async def test_reset_password_updates_hash_and_writes_audit() -> None:
    await init_db()
    actor_email = f"reset-actor-{uuid4()}@example.com"
    target_email = f"reset-target-{uuid4()}@example.com"
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        actor = User(email=actor_email, password_hash=hash_password("actor-password"), display_name="Reset actor")
        target = User(email=target_email, password_hash=hash_password("old-password"), display_name="Reset target")
        session.add_all([actor, target])
        await session.flush()
        session.add(UserRole(user_id=actor.id, role_id=role.id))
        await session.flush()

        result = await reset_password(
            target.id,
            UserPasswordReset(password="new-password-123"),
            session,
            actor,
        )

        assert result.id == target.id
        await session.refresh(target)
        assert verify_password("new-password-123", target.password_hash)
        assert not verify_password("old-password", target.password_hash)
        audit = await session.scalar(
            select(AuditLog).where(
                AuditLog.actor_id == actor.id,
                AuditLog.action == "user.password_reset",
                AuditLog.resource_id == target.id,
            )
        )
        assert audit is not None
        assert audit.metadata_json == {}

        await session.execute(delete(AuditLog).where(AuditLog.id == audit.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == actor.id))
        await session.execute(delete(User).where(User.id.in_([actor.id, target.id])))
        await session.commit()
