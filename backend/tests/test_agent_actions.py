from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.agent import actions as agent_actions
from app.agent.actions import (
    ACTION_CREATE_TASK,
    compute_next_run_utc,
    compute_plan_hash,
    parse_action_text,
)
from app.core.statuses import AgentRunStatus, TaskStatus
from app.db import SessionLocal, init_db
from app.models import (
    AgentCheckpoint,
    AgentMessage,
    AgentRun,
    AgentThread,
    ApprovalRequest,
    AuditLog,
    BrowserProfile,
    BrowserProfileEvent,
    ManagedRole,
    Role,
    Task,
    TaskTemplate,
    User,
    UserAccountScope,
    UserRole,
    XAccount,
)
from app.routers.agent import (
    confirm_action,
    preview_action,
    reject_action,
)
from app.services.browser_prepare import BrowserPrepareResult
from app.schemas import (
    AgentActionConfirmRequest,
    AgentActionPreviewRequest,
    AgentRunAction,
)


async def _seed_operator_with_role(session, *, region="US", role_name=None):
    user = User(email=f"action-{uuid4()}@example.com", password_hash="test", display_name="Action Op")
    session.add(user)
    await session.flush()
    admin = await session.scalar(select(Role).where(Role.name == "admin"))
    session.add(UserRole(user_id=user.id, role_id=admin.id))
    account = XAccount(username=f"act_{uuid4().hex[:10]}", status="active")
    session.add(account)
    await session.flush()
    role = ManagedRole(
        role_id=f"ext-{uuid4().hex[:8]}",
        name=role_name or f"Leah Morgan {uuid4().hex[:4]}",
        profile_id=f"p-{uuid4().hex[:8]}",
        account_id=account.id,
        x_account=account.username,
        region=region,
    )
    session.add(role)
    session.add(
        BrowserProfile(provider="bitbrowser", profile_id=role.profile_id, account_id=account.id, status="active")
    )
    await session.flush()
    return user, role, account


async def _purge(session, *users, roles=(), accounts=()) -> None:
    """Remove everything this file seeds; later suites count global rows."""
    user_ids = [user.id for user in users]
    if user_ids:
        threads = select(AgentThread.id).where(AgentThread.user_id.in_(user_ids))
        runs = select(AgentRun.id).where(AgentRun.thread_id.in_(threads))
        await session.execute(delete(AgentCheckpoint).where(AgentCheckpoint.run_id.in_(runs)))
        await session.execute(delete(AgentMessage).where(AgentMessage.thread_id.in_(threads)))
        await session.execute(delete(AgentRun).where(AgentRun.thread_id.in_(threads)))
        await session.execute(delete(AgentThread).where(AgentThread.id.in_(threads)))
        tasks = select(Task.id).where(Task.created_by.in_(user_ids))
        await session.execute(delete(ApprovalRequest).where(ApprovalRequest.task_id.in_(tasks)))
        await session.execute(delete(Task).where(Task.created_by.in_(user_ids)))
        await session.execute(delete(TaskTemplate).where(TaskTemplate.created_by.in_(user_ids)))
        await session.execute(delete(AuditLog).where(AuditLog.actor_id.in_(user_ids)))
        await session.execute(delete(UserRole).where(UserRole.user_id.in_(user_ids)))
        await session.execute(delete(User).where(User.id.in_(user_ids)))
    role_ids = [role.id for role in roles]
    if role_ids:
        await session.execute(delete(ManagedRole).where(ManagedRole.id.in_(role_ids)))
    account_ids = [account.id for account in accounts]
    if account_ids:
        profile_rows = select(BrowserProfile.id).where(BrowserProfile.account_id.in_(account_ids))
        await session.execute(delete(BrowserProfileEvent).where(BrowserProfileEvent.profile_id.in_(profile_rows)))
        await session.execute(delete(BrowserProfile).where(BrowserProfile.account_id.in_(account_ids)))
        await session.execute(delete(UserAccountScope).where(UserAccountScope.account_id.in_(account_ids)))
        await session.execute(delete(XAccount).where(XAccount.id.in_(account_ids)))
    await session.commit()


def test_rule_parser_extracts_daily_video_post() -> None:
    draft = parse_action_text("每天晚上10点让 Leah Morgan 发布一条视频", ["Leah Morgan"])
    assert draft.action == ACTION_CREATE_TASK
    assert draft.task_type == "x.post.publish"
    assert draft.media_type == "video"
    assert draft.schedule_type == "daily"
    assert draft.local_time == "22:00"
    assert draft.role_name == "Leah Morgan"


def test_rule_parser_extracts_weekly_and_interval() -> None:
    weekly = parse_action_text("每周五晚上8点让 Leah Morgan 回复评论", ["Leah Morgan"])
    assert weekly.schedule_type == "weekly"
    assert weekly.weekday == 4
    assert weekly.local_time == "20:00"
    assert weekly.task_type == "x.reply.draft"

    interval = parse_action_text("每隔30分钟浏览互动一次", [])
    assert interval.schedule_type == "interval"
    assert interval.interval_minutes == 30
    assert interval.task_type == "x.engagement.run"


def test_rule_parser_extracts_explicit_timezone() -> None:
    draft = parse_action_text("每天北京时间 9:30 让 Leah Morgan 发帖", ["Leah Morgan"])
    assert draft.local_time == "09:30"
    assert draft.explicit_timezone == "Asia/Shanghai"


def test_rule_parser_missing_time_is_not_guessed() -> None:
    draft = parse_action_text("每天让 Leah Morgan 发帖", ["Leah Morgan"])
    assert draft.local_time == ""
    assert draft.schedule_type == "daily"


def test_rule_parser_recognizes_task_control_reference() -> None:
    draft = parse_action_text("暂停任务：task-202609-abc123")
    assert draft.action == agent_actions.ACTION_PAUSE_TASK
    assert draft.task_reference == "task-202609-abc123"


def test_next_run_is_dst_safe() -> None:
    # 2026-11-01 is the US DST fallback date in America/New_York.
    now = datetime(2026, 10, 31, 20, 0, tzinfo=UTC)
    first = compute_next_run_utc("daily", "22:00", "America/New_York", now=now)
    assert first is not None and first.tzinfo == UTC
    local_first = first.astimezone(ZoneInfo("America/New_York"))
    assert (local_first.hour, local_first.minute) == (22, 0)
    second = compute_next_run_utc("daily", "22:00", "America/New_York", now=first)
    local_second = second.astimezone(ZoneInfo("America/New_York"))
    assert (local_second.hour, local_second.minute) == (22, 0)
    # Crossing the fallback keeps the wall clock and shifts the UTC offset.
    assert local_first.utcoffset() != local_second.utcoffset()


def test_next_run_requires_known_timezone() -> None:
    assert compute_next_run_utc("daily", "22:00", "") is None
    assert compute_next_run_utc("daily", "22:00", "Not/AZone") is None


@pytest.mark.asyncio
async def test_preview_disabled_by_default(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", False)
    async with SessionLocal() as session:
        user = User(email=f"off-{uuid4()}@example.com", password_hash="test")
        session.add(user)
        await session.flush()
        with pytest.raises(HTTPException) as denied:
            await preview_action(
                AgentActionPreviewRequest(message="每天晚上10点发帖"), session, user
            )
        assert denied.value.status_code == 403
        await _purge(session, user)


@pytest.mark.asyncio
async def test_preview_builds_plan_and_run(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", True)
    async with SessionLocal() as session:
        user, role, account = await _seed_operator_with_role(session)
        draft = await preview_action(
            AgentActionPreviewRequest(message=f"每天晚上10点让 {role.name} 发布一条视频"),
            session,
            user,
        )
        assert draft.error_code == ""
        assert draft.action == ACTION_CREATE_TASK
        assert draft.task_type == "x.post.publish"
        assert draft.role_id == role.id
        assert draft.account_id == account.id
        assert draft.schedule_type == "daily"
        assert draft.schedule_config == {"time": "22:00"}
        assert draft.timezone == "America/New_York"
        assert draft.card["时区"] == "America/New_York"
        assert draft.card["审批要求"] == "需要审批"
        run = await session.get(AgentRun, draft.run_id)
        assert run is not None
        assert run.status == AgentRunStatus.PLANNED
        assert run.plan["plan_version"] == agent_actions.PLAN_VERSION
        assert run.plan["plan_hash"]
        await _purge(session, user, roles=[role], accounts=[account])


@pytest.mark.asyncio
async def test_pause_preview_only_requires_task_reference(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", True)
    async with SessionLocal() as session:
        user, role, account = await _seed_operator_with_role(session)
        draft = await preview_action(
            AgentActionPreviewRequest(message="暂停任务：task-202609-abc123"),
            session,
            user,
        )
        assert draft.error_code == ""
        assert draft.action == agent_actions.ACTION_PAUSE_TASK
        assert draft.params["task_reference"] == "task-202609-abc123"
        assert draft.role_id == ""
        assert draft.plan.steps[-1] == "等待用户确认后暂停任务"
        await _purge(session, user, roles=[role], accounts=[account])


@pytest.mark.asyncio
async def test_auto_task_preview_blocks_confirmation_when_browser_preflight_fails(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", True)

    async def failed_prepare(*_args, **_kwargs):
        return BrowserPrepareResult(
            ready=False,
            attempts=3,
            error_code="CDP_NOT_READY",
            message="重试 3 次后仍未检测到 CDP WebSocket 地址。",
        )

    monkeypatch.setattr("app.routers.agent.prepare_role_environment", failed_prepare)
    async with SessionLocal() as session:
        user, role, account = await _seed_operator_with_role(session)
        draft = await preview_action(
            AgentActionPreviewRequest(
                message=f"每天晚上10点让 {role.name} 发布一条视频",
                prepare_environment=True,
            ),
            session,
            user,
        )
        assert draft.error_code == "CDP_NOT_READY"
        assert "browser_environment" in draft.missing_fields
        with pytest.raises(HTTPException) as blocked:
            await confirm_action(
                draft.run_id,
                AgentActionConfirmRequest(plan_hash=draft.plan.plan_hash),
                session,
                user,
            )
        assert blocked.value.status_code == 422
        await _purge(session, user, roles=[role], accounts=[account])


@pytest.mark.asyncio
async def test_preview_reports_role_not_found(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", True)
    async with SessionLocal() as session:
        user, role, account = await _seed_operator_with_role(session)
        draft = await preview_action(
            AgentActionPreviewRequest(message="每天晚上10点让 陌生角色 发布视频"), session, user
        )
        assert draft.error_code == agent_actions.ROLE_NOT_FOUND
        assert draft.missing_fields
        await _purge(session, user, roles=[role], accounts=[account])


@pytest.mark.asyncio
async def test_preview_reports_ambiguous_role(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", True)
    async with SessionLocal() as session:
        user, role_a, account_a = await _seed_operator_with_role(session, role_name="Morgan Twins")
        role_b_owner, role_b, account_b = await _seed_operator_with_role(session, role_name="Morgan Twins")
        draft = await preview_action(
            AgentActionPreviewRequest(message="每天晚上10点让 Morgan Twins 发布视频"), session, user
        )
        assert draft.error_code == agent_actions.ROLE_AMBIGUOUS
        # The model never guesses; the backend asks the user to choose.
        assert draft.card or draft.message
        await _purge(session, user, role_b_owner, roles=[role_a, role_b], accounts=[account_a, account_b])


@pytest.mark.asyncio
async def test_confirm_requires_matching_hash(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", True)
    async with SessionLocal() as session:
        user, role, account = await _seed_operator_with_role(session)
        draft = await preview_action(
            AgentActionPreviewRequest(message=f"每天晚上10点让 {role.name} 发布一条视频"),
            session,
            user,
        )
        with pytest.raises(HTTPException) as mismatch:
            await confirm_action(
                draft.run_id,
                AgentActionConfirmRequest(plan_hash="0" * 64),
                session,
                user,
            )
        assert mismatch.value.status_code == 409
        await _purge(session, user, roles=[role], accounts=[account])


@pytest.mark.asyncio
async def test_confirm_creates_recurring_template(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", True)
    async with SessionLocal() as session:
        user, role, account = await _seed_operator_with_role(session)
        draft = await preview_action(
            AgentActionPreviewRequest(message=f"每天晚上10点让 {role.name} 发布一条视频"),
            session,
            user,
        )
        result = await confirm_action(
            draft.run_id,
            AgentActionConfirmRequest(plan_hash=draft.plan.plan_hash),
            session,
            user,
        )
        assert result.created == "task_template"
        assert result.template_id
        template = await session.get(TaskTemplate, result.template_id)
        assert template is not None
        assert template.enabled is True
        assert template.schedule_type == "daily"
        assert template.schedule_config == {"time": "22:00"}
        assert template.schedule_timezone == "America/New_York"
        assert template.managed_role_id == role.id
        assert template.target_accounts == [account.id]
        assert template.next_run_at is not None
        run = await session.get(AgentRun, draft.run_id)
        assert run.status == AgentRunStatus.CONFIRMED
        await _purge(session, user, roles=[role], accounts=[account])


@pytest.mark.asyncio
async def test_confirm_creates_one_shot_task_with_schedule(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", True)
    async with SessionLocal() as session:
        user, role, account = await _seed_operator_with_role(session)
        draft = await preview_action(
            AgentActionPreviewRequest(message=f"今晚22点让 {role.name} 发一条图片"),
            session,
            user,
        )
        assert draft.schedule_type == "once"
        result = await confirm_action(
            draft.run_id,
            AgentActionConfirmRequest(plan_hash=draft.plan.plan_hash),
            session,
            user,
        )
        assert result.created == "task"
        assert result.task_id
        task = await session.get(Task, result.task_id)
        assert task is not None
        assert task.scheduled_at is not None
        assert task.managed_role_id == role.id
        assert task.schedule_timezone == "America/New_York"
        # The test env runs global dry-run, so the task skips approval; live
        # posting (dry_run=False) would land in PENDING_APPROVAL.
        assert task.dry_run is True
        assert task.status == TaskStatus.PENDING
        approval = await session.scalar(
            select(ApprovalRequest).where(ApprovalRequest.task_id == task.id)
        )
        assert approval is None
        # Second confirm of the same run is refused (idempotency by run state).
        with pytest.raises(HTTPException) as repeat:
            await confirm_action(
                draft.run_id,
                AgentActionConfirmRequest(plan_hash=draft.plan.plan_hash),
                session,
                user,
            )
        assert repeat.value.status_code == 409
        await _purge(session, user, roles=[role], accounts=[account])


@pytest.mark.asyncio
async def test_confirm_blocks_incomplete_draft(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", True)
    async with SessionLocal() as session:
        user, role, account = await _seed_operator_with_role(session)
        draft = await preview_action(
            AgentActionPreviewRequest(message=f"每天让 {role.name} 发帖"),  # no time
            session,
            user,
        )
        assert draft.missing_fields
        with pytest.raises(HTTPException) as blocked:
            await confirm_action(
                draft.run_id,
                AgentActionConfirmRequest(plan_hash=draft.plan.plan_hash),
                session,
                user,
            )
        assert blocked.value.status_code == 422
        await _purge(session, user, roles=[role], accounts=[account])


@pytest.mark.asyncio
async def test_reject_marks_run_rejected(monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr("app.routers.agent.settings.agent_actions_enabled", True)
    async with SessionLocal() as session:
        user, role, account = await _seed_operator_with_role(session)
        draft = await preview_action(
            AgentActionPreviewRequest(message=f"每天晚上10点让 {role.name} 发布视频"),
            session,
            user,
        )
        run = await reject_action(draft.run_id, AgentRunAction(note="不想要了"), session, user)
        assert run.status == AgentRunStatus.REJECTED
        tasks = list((await session.scalars(select(Task).where(Task.idempotency_key == f"agent-action:{draft.run_id}"))).all())
        assert tasks == []
        await _purge(session, user, roles=[role], accounts=[account])


def test_plan_hash_detects_tampering() -> None:
    from app.schemas import AgentExecutionPlan

    plan = AgentExecutionPlan(action="create_task", task_type="x.post.publish", plan_version=2)
    plan.plan_hash = compute_plan_hash(plan)
    tampered = plan.model_copy(update={"task_type": "x.reply.draft"})
    assert compute_plan_hash(tampered) != plan.plan_hash
