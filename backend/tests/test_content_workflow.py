import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.db import SessionLocal, init_db
from app.models import (
    AccountPolicy,
    ContentItem,
    ContentVersion,
    MetricsDaily,
    Role,
    Task,
    User,
    UserRole,
    XAccount,
)
from app.routers.accounts import get_account_policy, update_account_policy
from app.routers.contents import schedule_content, update_content
from app.routers.tasks import confirm_publish_result
from app.schemas import (
    AccountPolicyUpdate,
    ContentScheduleRequest,
    ContentUpdate,
    PublishConfirmation,
)
from app.services.media import MediaValidationError, validate_media_refs
from app.tools.adapters import XAutoPostAdapter, execute_registered_tool
from app.tools.base import ToolContext, ToolResult
from app.worker.tasks import persist_result


async def _admin(email: str) -> User:
    user = User(email=email, password_hash="test", display_name="Workflow test")
    async with SessionLocal() as session:
        session.add(user)
        await session.flush()
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        session.add(UserRole(user_id=user.id, role_id=role.id))
        await session.commit()
    return user


def test_post_publish_adapter_creates_external_task_and_preserves_unknown_result(monkeypatch, tmp_path) -> None:
    calls: list[list[str]] = []

    def fake_run(command, cwd, context, env=None, **_kwargs):
        calls.append(command)
        if "create" in command:
            return ToolResult(True, data={"stdout": "taskId=external-1 status=scheduled"})
        return ToolResult(True, data={"stdout": "taskId=external-1 status=needs_review error=unknown"})

    roles_file = tmp_path / "config" / "roles.json"
    roles_file.parent.mkdir()
    roles_file.write_text(
        json.dumps({"roles": [{"roleId": "role-1", "region": "US", "enabled": False}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr("app.tools.adapters.settings.allow_existing_tool_execution", True)
    monkeypatch.setattr("app.tools.adapters.settings.x_auto_post_root", str(tmp_path))
    monkeypatch.setattr(XAutoPostAdapter, "_run", staticmethod(fake_run))
    result = execute_registered_tool(
        "x.post.publish",
        {"role_id": "role-1", "text": "A post"},
        ToolContext(
            request_id="publish-1",
            user_id="user-1",
            dry_run=False,
            approved=True,
            allow_external_execution=True,
        ),
    )
    assert result.success is False
    assert result.error_code == "RESULT_UNCONFIRMED"
    assert result.data["external_task_id"] == "external-1"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_unknown_publish_result_requires_manual_confirmation() -> None:
    await init_db()
    email = f"confirmation-{uuid4()}@example.com"
    user = await _admin(email)
    async with SessionLocal() as session:
        account = XAccount(username=f"confirm_{uuid4().hex[:8]}", display_name="Confirm account")
        content = ContentItem(account_id=None, created_by=user.id, body="Unconfirmed post", status="scheduled")
        session.add_all([account, content])
        await session.flush()
        content.account_id = account.id
        task = Task(
            type="x.post.publish",
            status="queued",
            created_by=user.id,
            target_accounts=[account.id],
            params={"content_id": content.id},
            dry_run=False,
        )
        session.add(task)
        await session.commit()
        task_id = task.id
        content_id = content.id
        account_id = account.id

    await persist_result(
        task_id,
        "x.post.publish",
        {"content_id": content_id},
        {"dry_run": False},
        {"success": False, "error_code": "RESULT_UNCONFIRMED", "message": "No evidence"},
    )
    async with SessionLocal() as session:
        task = await session.get(Task, task_id)
        content = await session.get(ContentItem, content_id)
        assert task is not None and task.status == "needs_review"
        assert content is not None and content.status == "scheduled"
        confirmed = await confirm_publish_result(
            task_id,
            PublishConfirmation(note="Verified on X", post_url="https://x.com/i/status/1"),
            session,
            user,
        )
        assert confirmed.status == "success"
        assert content.status == "published"
        metric = await session.scalar(
            select(MetricsDaily).where(MetricsDaily.account_id == account_id)
        )
        assert metric is not None and metric.posts == 1
        await session.execute(delete(Task).where(Task.id == task_id))
        await session.execute(delete(MetricsDaily).where(MetricsDaily.account_id == account_id))
        await session.execute(delete(ContentItem).where(ContentItem.id == content_id))
        await session.execute(delete(XAccount).where(XAccount.id == account_id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_content_schedule_requires_approval_and_keeps_version_snapshot() -> None:
    await init_db()
    email = f"content-workflow-{uuid4()}@example.com"
    user = await _admin(email)
    async with SessionLocal() as session:
        account = XAccount(username=f"workflow_{uuid4().hex[:8]}", display_name="Workflow account")
        content = ContentItem(
            account_id=None,
            created_by=user.id,
            body="A reviewed post",
            status="draft",
        )
        session.add_all([account, content])
        await session.flush()
        content.account_id = account.id
        content.status = "approved"
        task = await schedule_content(
            content.id,
            ContentScheduleRequest(
                scheduled_at=datetime.now(UTC) + timedelta(minutes=10),
                dry_run=True,
            ),
            session,
            user,
        )
        assert task.type == "x.post.publish"
        assert task.status == "pending"
        assert task.target_accounts == [account.id]
        assert task.params["body"] == "A reviewed post"
        version = await session.scalar(select(ContentVersion).where(ContentVersion.content_id == content.id))
        assert version is not None
        assert task.params["content_version_id"] == version.id
        assert content.status == "scheduled"
        with pytest.raises(HTTPException) as immutable:
            await update_content(content.id, ContentUpdate(body="Changed after scheduling"), session, user)
        assert immutable.value.status_code == 409
        with pytest.raises(HTTPException) as duplicate:
            await schedule_content(content.id, ContentScheduleRequest(), session, user)
        assert duplicate.value.status_code == 409

        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(ContentVersion).where(ContentVersion.content_id == content.id))
        await session.execute(delete(ContentItem).where(ContentItem.id == content.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_account_policy_is_versioned_and_media_paths_are_bounded() -> None:
    await init_db()
    email = f"policy-workflow-{uuid4()}@example.com"
    user = await _admin(email)
    async with SessionLocal() as session:
        account = XAccount(username=f"policy_{uuid4().hex[:8]}", display_name="Policy account")
        session.add(account)
        await session.flush()
        policy = await get_account_policy(account.id, session, user)
        assert policy.version == 1
        updated = await update_account_policy(
            account.id,
            AccountPolicyUpdate(persona="Concise operator", limits={"posts": 2}),
            session,
            user,
        )
        assert updated.version == 2
        assert updated.limits == {"posts": 2}
        with pytest.raises(HTTPException) as invalid_limit:
            await update_account_policy(
                account.id,
                AccountPolicyUpdate(limits={"posts": -1}),
                session,
                user,
            )
        assert invalid_limit.value.status_code == 422
        with pytest.raises(MediaValidationError):
            validate_media_refs(["..\\secrets.txt"])
        with pytest.raises(MediaValidationError):
            validate_media_refs(["C:\\secrets\\token.png"])
        await session.execute(delete(AccountPolicy).where(AccountPolicy.account_id == account.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()
