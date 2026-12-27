from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.statuses import ApprovalStatus, TaskStatus
from app.db import SessionLocal, init_db
from app.models import (
    ApprovalRequest,
    AuditLog,
    BrowserProfile,
    Role,
    SocialActionEvent,
    Task,
    ToolInvocation,
    User,
    UserRole,
    XAccount,
)
from app.routers.approvals import request_change, resubmit
from app.routers.tasks import (
    _read_reply_progress,
    _read_post_progress,
    _runner_is_active,
    cancel_task,
    create_reply_publish_task,
)
from app.schemas import (
    ApprovalDecision,
    ReplyPublishCreate,
)
from app.worker.tasks import persist_result


def test_runner_status_ignores_reused_pid_from_unrelated_process(tmp_path, monkeypatch) -> None:
    pid_file = tmp_path / "supervisor.pid"
    pid_file.write_text("1234", encoding="utf-8")

    class FakeProcess:
        def cmdline(self):
            return ["powershell.exe", "Get-Content runner.pid"]

    monkeypatch.setattr("app.routers.tasks.psutil.Process", lambda _pid: FakeProcess())

    assert _runner_is_active(tmp_path) is False


def test_runner_status_accepts_reply_runner_process(tmp_path, monkeypatch) -> None:
    pid_file = tmp_path / "reply_process.pid"
    pid_file.write_text("1234", encoding="utf-8")

    class FakeProcess:
        def cmdline(self):
            return ["python.exe", "-m", "app.tools.x_reply_runner", "publish"]

    monkeypatch.setattr("app.routers.tasks.psutil.Process", lambda _pid: FakeProcess())

    assert _runner_is_active(tmp_path) is True


def test_post_progress_reads_task_scoped_status(tmp_path, monkeypatch) -> None:
    task_id = "post-progress-test"
    run_dir = tmp_path / "tasks" / task_id / "x-auto-post-runtime"
    run_dir.mkdir(parents=True)
    (tmp_path / "tasks" / task_id / "post_execution.json").write_text(
        '{"external_task_id":"external-1"}', encoding="utf-8"
    )
    (run_dir / "tasks.json").write_text(
        '[{"taskId":"external-1","status":"uploading","updatedAt":"2026-09-07T05:00:00+00:00"}]',
        encoding="utf-8",
    )
    monkeypatch.setattr("app.routers.tasks.settings.web_runtime_root", str(tmp_path))

    progress = _read_post_progress(task_id)

    assert progress["stage"] == "正在上传视频素材"
    assert progress["runtime_status"] == "uploading"
    assert progress["runtime_active"] is False
    assert progress["updated_at"] == "2026-09-07T05:00:00+00:00"


@pytest.mark.asyncio
async def test_cancel_post_is_blocked_after_publish_stage(tmp_path, monkeypatch) -> None:
    await init_db()
    email = f"cancel-publish-{uuid4()}@example.com"
    task_id = str(uuid4())
    run_dir = tmp_path / "tasks" / task_id
    runtime_dir = run_dir / "x-auto-post-runtime"
    runtime_dir.mkdir(parents=True)
    (run_dir / "post_execution.json").write_text('{"external_task_id":"external-publish"}', encoding="utf-8")
    (runtime_dir / "tasks.json").write_text(
        '[{"taskId":"external-publish","status":"publishing","updatedAt":"2026-09-07T05:00:00+00:00"}]',
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "web_runtime_root", str(tmp_path))
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Cancel publish")
        session.add(user)
        await session.flush()
        task = Task(
            id=task_id,
            type="x.post.publish",
            status=TaskStatus.RUNNING,
            created_by=user.id,
            target_accounts=[],
            params={},
            dry_run=False,
        )
        session.add(task)
        await session.commit()

        with pytest.raises(HTTPException) as blocked:
            await cancel_task(task.id, session, user)
        assert blocked.value.status_code == 409
        await session.refresh(task)
        assert task.status == TaskStatus.RUNNING

        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


def test_reply_progress_reads_web_runtime_directory(tmp_path, monkeypatch) -> None:
    task_id = "reply-progress-test"
    event_dir = tmp_path / "tasks" / task_id / "runtime" / "account-1" / "state"
    event_dir.mkdir(parents=True)
    (event_dir / "runner_events.jsonl").write_text(
        '{"ts":"2026-09-05T09:00:00+08:00","event":"scan_result","candidate_count":12}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("app.routers.tasks.settings.web_runtime_root", str(tmp_path))

    progress = _read_reply_progress(task_id)

    assert progress["updated_at"] == "2026-09-05T09:00:00+08:00"
    assert progress["stage"] == "已扫描 12 条候选内容"


def test_reply_progress_uses_confirmed_state_when_runner_stops_before_summary(tmp_path, monkeypatch) -> None:
    task_id = "reply-partial-progress-test"
    state_dir = tmp_path / "tasks" / task_id / "runtime" / "account-1" / "state"
    state_dir.mkdir(parents=True)
    (state_dir / "replied_tweets.json").write_text(
        '{"updated_at":"2026-09-07T14:54:56+08:00","tweet_ids":["tweet-1"]}',
        encoding="utf-8",
    )
    (state_dir / "runner_events.jsonl").write_text(
        '{"ts":"2026-09-07T14:54:56+08:00","event":"publish_attempt","index":1,"total":3}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("app.routers.tasks.settings.web_runtime_root", str(tmp_path))

    progress = _read_reply_progress(task_id)

    assert progress["published"] == 1
    assert progress["published_comment_count"] == 1
    assert progress["total"] == 3


@pytest.mark.asyncio
async def test_persist_result_records_partial_reply_event(tmp_path, monkeypatch) -> None:
    await init_db()
    monkeypatch.setattr(settings, "web_runtime_root", str(tmp_path))
    task_id = str(uuid4())
    state_dir = tmp_path / "tasks" / task_id / "runtime" / "X-Account-02" / "state"
    state_dir.mkdir(parents=True)
    (state_dir / "replied_tweets.json").write_text(
        '{"updated_at":"2026-09-07T14:54:56+08:00","tweet_ids":["tweet-1"]}',
        encoding="utf-8",
    )
    (state_dir / "runner_events.jsonl").write_text(
        '{"ts":"2026-09-07T14:54:56+08:00","event":"publish_attempt","index":1,"total":3}\n',
        encoding="utf-8",
    )
    email = f"partial-reply-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Partial reply")
        account = XAccount(id=f"acct-{uuid4()}", username=f"partial_{uuid4().hex[:8]}")
        session.add_all([user, account])
        await session.flush()
        session.add(BrowserProfile(name="X-Account-02", profile_id=f"profile-{uuid4()}", account_id=account.id))
        task = Task(
            id=task_id,
            type="x.reply.draft",
            status=TaskStatus.RUNNING,
            created_by=user.id,
            target_accounts=[account.id],
            params={},
            dry_run=False,
        )
        session.add(task)
        await session.commit()

        await persist_result(
            task_id,
            "x.reply.draft",
            {"account_ids": [account.id]},
            {"account_ids": [account.id], "dry_run": False},
            {"success": False, "error_code": "TOOL_EXIT_NONZERO", "message": "runner stopped"},
        )

        await session.refresh(task)
        event = await session.scalar(select(SocialActionEvent).where(SocialActionEvent.task_id == task_id))
        assert task.status == TaskStatus.PARTIAL_SUCCESS
        assert task.params["execution_summary"]["published"] == 1
        assert event is not None
        assert event.target_platform_id == "tweet-1"

        await session.execute(delete(SocialActionEvent).where(SocialActionEvent.task_id == task_id))
        await session.execute(delete(ToolInvocation).where(ToolInvocation.task_id == task_id))
        await session.execute(delete(Task).where(Task.id == task_id))
        await session.execute(delete(BrowserProfile).where(BrowserProfile.account_id == account.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_publish_drafts_creates_live_task_from_completed_source() -> None:
    await init_db()
    email = f"publish-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Publish test")
        session.add(user)
        await session.flush()
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        session.add(UserRole(user_id=user.id, role_id=role.id))
        account = XAccount(id="acct-1", username=f"publish_{uuid4().hex[:8]}")
        session.add(account)
        await session.flush()
        source = Task(
            type="x.reply.draft",
            status="success",
            created_by=user.id,
            target_accounts=["acct-1"],
            params={},
            dry_run=True,
        )
        session.add(source)
        await session.flush()
        session.add(
            ToolInvocation(
                task_id=source.id,
                tool_name="x.reply.draft",
                status="success",
                result_summary={
                    "data": {
                        "drafts": [
                            {
                                "account_id": "acct-1",
                                "target_post_id": "tweet-1",
                                "url": "https://x.com/i/status/tweet-1",
                                "author_name": "Author",
                                "author_handle": "author",
                                "english": "A reviewed reply",
                                "chinese": "审核后的回复",
                                "attach_photo": False,
                            }
                        ]
                    }
                },
            )
        )
        await session.flush()

        publish_task = await create_reply_publish_task(
            source.id,
            ReplyPublishCreate(
                drafts=[
                    {
                        "account_id": "acct-1",
                        "target_post_id": "tweet-1",
                        "url": "https://x.com/i/status/tweet-1",
                        "author_name": "Author",
                        "author_handle": "author",
                        "english": "A reviewed reply",
                    }
                ]
            ),
            session,
            user,
        )

        assert publish_task.type == "x.reply.publish"
        assert publish_task.status == TaskStatus.PENDING_APPROVAL
        assert publish_task.dry_run is False
        assert publish_task.params["source_task_id"] == source.id
        approval = await session.scalar(select(ApprovalRequest).where(ApprovalRequest.task_id == publish_task.id))
        assert approval is not None and approval.status == ApprovalStatus.PENDING

        await session.execute(delete(ApprovalRequest).where(ApprovalRequest.task_id == publish_task.id))
        await session.execute(delete(Task).where(Task.id.in_([source.id, publish_task.id])))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_request_change_returns_task_for_edit_and_resubmission() -> None:
    await init_db()
    email = f"approval-change-{uuid4()}@example.com"
    async with SessionLocal() as session:
        user = User(email=email, password_hash="test", display_name="Approval change")
        session.add(user)
        await session.flush()
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        session.add(UserRole(user_id=user.id, role_id=role.id))
        task = Task(
            type="x.reply.publish",
            status=TaskStatus.PENDING_APPROVAL,
            created_by=user.id,
            target_accounts=[],
            params={"drafts": [{"account_id": "acct-1", "target_post_id": "post-1", "english": "draft"}]},
            dry_run=False,
        )
        session.add(task)
        await session.flush()
        approval = ApprovalRequest(task_id=task.id)
        session.add(approval)
        await session.commit()

        changed = await request_change(
            approval.id,
            ApprovalDecision(note="请补充更具体的产品价值"),
            session,
            user,
        )
        assert changed.status == ApprovalStatus.CHANGES_REQUESTED
        await session.refresh(task)
        assert task.status == TaskStatus.CHANGES_REQUESTED

        with pytest.raises(HTTPException) as missing_note:
            await request_change(approval.id, ApprovalDecision(), session, user)
        assert missing_note.value.status_code == 422

        reopened = await resubmit(approval.id, ApprovalDecision(note="已按意见修改"), session, user)
        assert reopened.status == ApprovalStatus.PENDING
        await session.refresh(task)
        assert task.status == TaskStatus.PENDING_APPROVAL
        audit_actions = set(
            await session.scalars(
                select(AuditLog.action).where(AuditLog.resource_id == task.id)
            )
        )
        assert {"approval.changes_requested", "approval.resubmitted"}.issubset(audit_actions)

        await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
        await session.execute(delete(ApprovalRequest).where(ApprovalRequest.id == approval.id))
        await session.execute(delete(Task).where(Task.id == task.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()
