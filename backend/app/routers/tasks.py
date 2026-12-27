import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from kombu.exceptions import OperationalError
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.permissions import (
    accessible_account_ids,
    effective_permission_codes,
    ensure_account_access,
    ensure_resource_access,
    has_full_account_scope,
    require_roles,
)
from app.core.statuses import TASK_TERMINAL_STATUSES, TaskStatus
from app.db import SessionLocal
from app.deps import current_user, db_session
from app.models import (
    AnalysisRun,
    ApprovalRequest,
    AuditLog,
    ContentItem,
    MetricsDaily,
    Task,
    TaskExecutionEvent,
    TaskTemplate,
    ToolInvocation,
    User,
)
from app.schemas import (
    PublishConfirmation,
    ReplyPublishCreate,
    TaskCreate,
    TaskExecutionEventRead,
    TaskPauseAction,
    TaskRead,
    ToolInvocationRead,
)
from app.services.approval_policy import task_has_approved_review, task_requires_approval
from app.services.controls import get_emergency_stop
from app.services.reply_runtime import read_reply_runtime
from app.services.task_control import cancel_task_runtime
from app.services.task_pause import PauseNotAllowed, pause_task, resume_task
from app.tools.registry import TOOL_REGISTRY
from app.worker.tasks import execute_tool

router = APIRouter(prefix="/tasks", tags=["tasks"])

ACTIVITY_LABELS = {
    "task_template.dispatch_skipped": "调度已跳过：已有任务正在执行",
    "task_template.created": "已创建任务配置",
    "task_template.updated": "已更新任务配置",
    "task_template.run": "已触发任务执行",
    "task_template.materialized": "调度器已创建执行任务",
    "task_template.deleted": "已删除任务配置",
    "task.created": "已创建任务",
    "task.cancelled": "已取消任务",
    "task.retried": "已重试任务",
    "task.execution_started": "任务开始执行",
    "task.runtime_recovered": "已恢复运行状态",
    "task.scheduler_duplicate_archived": "历史重复调度记录已归档",
}

# These are the only task types exposed by the operator-facing task center.
# Analysis runs and internal publish steps use their own controlled endpoints.
MANUAL_TASK_TYPES = frozenset({"x.post.publish", "x.reply.draft", "x.engagement.run"})
RUNNER_PROCESS_MARKERS = ("app.tools.x_reply_runner",)


def _runner_is_active(run_dir: Path) -> bool:
    for pid_file in [run_dir / "reply_process.pid"]:
        try:
            pid = int(pid_file.read_text(encoding="utf-8").strip())
            command_line = " ".join(psutil.Process(pid).cmdline()).lower()
        except (OSError, ValueError, psutil.Error):
            continue
        if any(marker in command_line for marker in RUNNER_PROCESS_MARKERS):
            return True
    return False


def _read_reply_progress(task_id: str) -> dict[str, Any]:
    run_dir = Path(settings.web_runtime_root).resolve() / "tasks" / task_id
    runtime = read_reply_runtime(task_id, settings.web_runtime_root)
    records = runtime["records"]
    published = int(runtime["published"] or 0)
    total = int(runtime["total"] or 0)
    draft_count = int(runtime["draft_count"] or 0)
    latest = records[-1] if records else {}
    event = str(latest.get("event", ""))
    stage = {
        "operation_started": "正在启动 Selenium/CDP 浏览器任务",
        "scan_started": "正在扫描 X 时间线",
        "scan_result": f"已扫描 {latest.get('candidate_count', 0)} 条候选内容",
        "scan_failed": "浏览器扫描失败",
        "drafts_started": "正在生成回复草案",
        "drafts_saved": f"已生成 {draft_count} 条评论文案，准备发布",
        "publish_attempt": f"正在发布回复（共 {latest.get('total', 0)} 条）",
        "publish_result": f"正在确认回复发布结果（{published}/{total}）",
        "publish_summary": f"回复任务结束，已确认 {published}/{total} 条",
    }.get(event, "正在处理")
    if event == "publish_result":
        stage = f"已发布 {published}/{total} 条评论" if total else "已发布评论"
    elif event == "wait" and published:
        stage = f"已发布 {published}/{total} 条评论，等待下一次评论"
    runtime_active = _runner_is_active(run_dir)
    if total and published >= total and not runtime_active:
        stage = f"已完成 {published}/{total} 条评论"
    progress = round(published / total * 100) if total else 0
    return {
        "runtime_active": runtime_active,
        "stage": stage,
        "progress": progress,
        "published": published,
        "total": total,
        "draft_count": draft_count,
        "published_comment_count": published,
        "updated_at": latest.get("ts"),
        "events": [
            {"time": item.get("ts"), "action": item.get("event"), "details": {key: value for key, value in item.items() if key in {"cycle", "total", "index", "count", "ok", "seconds", "confirmed"}}}
            for item in records[-20:]
        ],
    }


def _post_process_is_active(run_dir: Path) -> bool:
    pid_file = run_dir / "post_process.pid"
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        process = psutil.Process(pid)
        if process.status() == psutil.STATUS_ZOMBIE:
            return False
        command_line = " ".join(process.cmdline()).lower()
    except (OSError, ValueError, psutil.Error):
        return False
    return "app.cli" in command_line and " run " in f" {command_line} "


def _read_post_progress(task_id: str) -> dict[str, Any]:
    run_dir = Path(settings.web_runtime_root).resolve() / "tasks" / task_id
    task_file = run_dir / "x-auto-post-runtime" / "tasks.json"
    post_state_file = run_dir / "post_execution.json"
    external_task_id = ""
    try:
        external_task_id = str(
            json.loads(post_state_file.read_text(encoding="utf-8")).get("external_task_id", "")
        ).strip()
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    try:
        entries = json.loads(task_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        entries = []
    entry = (
        next(
            (
                item
                for item in entries
                if isinstance(item, dict)
                and (not external_task_id or str(item.get("taskId", "")) == external_task_id)
            ),
            None,
        )
        if isinstance(entries, list)
        else None
    )
    if not isinstance(entry, dict):
        return {
            "runtime_active": _post_process_is_active(run_dir),
            "runtime_status": "",
            "stage": "正在启动发帖工具",
            "progress": 0,
            "published": 0,
            "total": 1,
            "draft_count": 0,
            "updated_at": None,
            "events": [],
        }
    status = str(entry.get("status", "")).strip().lower()
    stage = {
        "browser_starting": "正在启动发帖浏览器",
        "composing": "正在填写发帖内容",
        "uploading": "正在上传视频素材",
        "publishing": "正在提交帖子",
        "published": "发帖已完成",
        "dry_run_complete": "预演已完成",
        "needs_review": "等待确认发帖结果",
        "retry_scheduled": "发帖失败，等待重试",
        "failed": "发帖失败",
    }.get(status, "正在处理发帖任务")
    updated_at = entry.get("updatedAt")
    published = 1 if status == "published" else 0
    return {
        "runtime_active": _post_process_is_active(run_dir),
        "runtime_status": status,
        "stage": stage,
        "progress": 100 if published else 0,
        "published": published,
        "total": 1,
        "draft_count": 0,
        "updated_at": updated_at,
        "events": (
            [{"time": updated_at, "action": status or "processing", "details": {"status": status}}]
            if updated_at
            else []
        ),
    }


@router.get("/activity")
async def task_activity(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[dict[str, object]]:
    allowed_accounts = await accessible_account_ids(session, user)
    full_scope = await has_full_account_scope(session, user)
    task_rows = list((await session.scalars(select(Task))).all())
    visible_task_ids = {
        task.id
        for task in task_rows
        if (
            set(task.target_accounts or []).issubset(allowed_accounts)
            if task.target_accounts
            else task.created_by == user.id or full_scope
        )
    }
    template_rows = list((await session.scalars(select(TaskTemplate))).all())
    visible_template_ids = {
        template.id
        for template in template_rows
        if (
            set(template.target_accounts or []).issubset(allowed_accounts)
            if template.target_accounts
            else template.created_by == user.id or full_scope
        )
    }
    result = await session.scalars(
        select(AuditLog)
        .where(AuditLog.resource_type.in_(["task", "task_template"]))
        .order_by(AuditLog.created_at.desc())
        .limit(100)
    )
    task_events = [
        {"id": item.id, "time": item.created_at, "action": ACTIVITY_LABELS.get(item.action, item.action), "resourceId": item.resource_id, "details": item.metadata_json or {}}
        for item in result.all()
        if (
            item.resource_type != "task" or item.resource_id in visible_task_ids
        ) and (
            item.resource_type != "task_template" or item.resource_id in visible_template_ids
        )
    ]
    collection_runs = await session.scalars(
        select(AnalysisRun)
        .where(AnalysisRun.source.in_(["web_scheduled_timeline", "web_competitor_timeline"]))
        .order_by(AnalysisRun.updated_at.desc())
        .limit(100)
    )
    collection_status_labels = {
        "queued": "数据采集已进入队列",
        "importing": "数据采集中",
        "completed": "数据采集完成",
        "failed": "数据采集失败",
    }
    collection_events = [
        {
            "id": f"collection-{run.id}",
            "time": run.finished_at or run.started_at or run.updated_at or run.created_at,
            "action": collection_status_labels.get(run.status, "数据采集已创建"),
            "resourceId": run.id,
            "taskType": "analytics.collection",
            "accountId": run.account_id,
            "collectionKind": run.kind,
            "competitorHandle": run.competitor_handle,
            "details": {
                "status": run.status,
                "采集类型": run.kind,
                "采集数量": run.item_count,
                "失败原因": run.error_message or "",
            },
        }
        for run in collection_runs.all()
        if (
            (run.account_id in allowed_accounts)
            if run.account_id
            else run.requested_by == user.id or full_scope
        )
    ]
    return sorted(task_events + collection_events, key=lambda item: item["time"], reverse=True)[:100]


@router.get("", response_model=list[TaskRead])
async def list_tasks(
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
    include_test: bool = False,
) -> list[Task]:
    query = select(Task)
    if not include_test:
        query = query.where(Task.params["exclude_from_operations_stats"].as_boolean().is_not(True))
    result = await session.scalars(query.order_by(Task.created_at.desc()).limit(100))
    allowed_accounts = await accessible_account_ids(session, user)
    full_scope = await has_full_account_scope(session, user)
    return [
        task
        for task in result.all()
        if (
            set(task.target_accounts or []).issubset(allowed_accounts)
            if task.target_accounts
            else task.created_by == user.id or full_scope
        )
    ]


@router.get("/{task_id}", response_model=TaskRead)
async def get_task(
    task_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> Task:
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    return task


@router.get("/{task_id}/progress")
async def get_task_progress(
    task_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> dict[str, Any]:
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    progress = (
        _read_reply_progress(task.id)
        if task.type in {"x.reply.draft", "x.reply.publish"}
        else _read_post_progress(task.id)
        if task.type == "x.post.publish"
        else {"runtime_active": False, "stage": "", "progress": 0, "published": 0, "published_comment_count": 0, "total": 0, "draft_count": 0, "updated_at": None, "events": []}
    )
    partial_runtime = (
        task.type in {"x.reply.draft", "x.reply.publish"}
        and int(progress.get("published", 0) or 0) > 0
        and int(progress.get("total", 0) or 0) > int(progress.get("published", 0) or 0)
        and task.status in {TaskStatus.FAILED, TaskStatus.CANCELLED}
    )
    if partial_runtime:
        previous_status = task.status
        task.status = TaskStatus.PARTIAL_SUCCESS
        task.params = {
            **task.params,
            "execution_summary": {
                "drafted": int(progress.get("draft_count", 0) or 0),
                "total": int(progress.get("total", 0) or 0),
                "published": int(progress.get("published", 0) or 0),
                "partial": True,
                "termination": "cancelled" if previous_status == TaskStatus.CANCELLED else "failed",
            },
        }
        await session.commit()
    if progress["runtime_active"] and task.status == TaskStatus.FAILED:
        task.status = TaskStatus.RUNNING
        task.last_error = None
        session.add(AuditLog(actor_id=user.id, action="task.runtime_recovered", resource_type="task", resource_id=task.id, metadata_json={"stage": progress["stage"]}))
        await session.commit()
    runtime_status = str(progress.get("runtime_status") or "")
    publish_in_flight = task.type == "x.post.publish" and runtime_status in {"publishing", "published", "needs_review"}
    return {
        "task_id": task.id,
        "status": task.status,
        **progress,
        "can_cancel": task.status not in TASK_TERMINAL_STATUSES and not publish_in_flight,
        "cancel_risk": "publish_verification" if publish_in_flight else None,
    }


@router.get("/{task_id}/invocations", response_model=list[ToolInvocationRead])
async def list_invocations(
    task_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> list[ToolInvocation]:
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    result = await session.scalars(
        select(ToolInvocation).where(ToolInvocation.task_id == task_id).order_by(ToolInvocation.created_at.desc())
    )
    return list(result.all())


@router.get("/{task_id}/execution-events", response_model=list[TaskExecutionEventRead])
async def list_execution_events(
    task_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> list[TaskExecutionEvent]:
    """Return the persisted lifecycle timeline used by recovery and the UI."""
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    result = await session.scalars(
        select(TaskExecutionEvent)
        .where(TaskExecutionEvent.task_id == task_id)
        .order_by(TaskExecutionEvent.created_at.asc())
        .limit(500)
    )
    return list(result.all())


@router.get("/{task_id}/events")
async def task_events(
    task_id: str,
    request: Request,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> StreamingResponse:
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)

    async def stream():
        last_payload = ""
        for _ in range(600):
            if await request.is_disconnected():
                break
            async with SessionLocal() as event_session:
                current = await event_session.get(Task, task_id)
                if current is None:
                    break
                latest_event = await event_session.scalar(
                    select(TaskExecutionEvent)
                    .where(TaskExecutionEvent.task_id == task_id)
                    .order_by(TaskExecutionEvent.created_at.desc())
                    .limit(1)
                )
                payload = json.dumps(
                    {
                        "task_id": current.id,
                        "status": current.status,
                        "updated_at": current.updated_at.isoformat(),
                        "event_id": latest_event.id if latest_event else "",
                        "event_type": latest_event.event_type if latest_event else "task.status",
                        "event_status": latest_event.status if latest_event else current.status,
                        "message": latest_event.message if latest_event else "",
                        "event_payload": latest_event.payload_json if latest_event else {},
                        "event_created_at": latest_event.created_at.isoformat() if latest_event else "",
                    },
                    ensure_ascii=False,
                )
            if payload != last_payload:
                event_id = latest_event.id if latest_event else current.id
                yield f"id: {event_id}\nevent: task\ndata: {payload}\n\n"
                last_payload = payload
            if current.status in TASK_TERMINAL_STATUSES:
                break
            await asyncio.sleep(1)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("", response_model=TaskRead, status_code=status.HTTP_201_CREATED)
async def create_task(
    payload: TaskCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> Task:
    await ensure_account_access(session, user, payload.target_accounts)
    if payload.type not in MANUAL_TASK_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Task center supports automatic post, reply, and browse-engagement tasks only",
        )
    permission_codes = await effective_permission_codes(session, user.id)
    task = Task(
        type=payload.type,
        created_by=user.id,
        target_accounts=payload.target_accounts,
        params=payload.params,
        dry_run=bool(payload.dry_run or settings.global_dry_run),
        idempotency_key=payload.idempotency_key,
        scheduled_at=payload.scheduled_at,
        permission_snapshot={"codes": list(permission_codes)},
        permission_version=1,
    )
    task.status = (
        TaskStatus.PENDING_APPROVAL
        if task_requires_approval(task.type, dry_run=task.dry_run)
        else TaskStatus.PENDING
    )
    session.add(task)
    await session.flush()
    if task.status == TaskStatus.PENDING_APPROVAL:
        session.add(ApprovalRequest(task_id=task.id))
    session.add(AuditLog(actor_id=user.id, action="task.created", resource_type="task", metadata_json={"type": payload.type, "live": True}))
    session.add(
        TaskExecutionEvent(
            task_id=task.id,
            event_type="task.created",
            status=str(task.status),
            message="任务已创建，等待调度或审批。",
            payload_json={"type": payload.type, "scheduled_at": str(payload.scheduled_at or "")},
        )
    )
    try:
        await session.commit()
        await session.refresh(task)
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Duplicate idempotency key") from exc
    return task


@router.post("/{task_id}/pause", response_model=TaskRead)
async def pause_task_endpoint(
    task_id: str,
    payload: TaskPauseAction,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> Task:
    """Pause a not-yet-executing task; the plan is kept for a later resume."""
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    if task.type == "x.post.publish":
        post_progress = _read_post_progress(task.id)
        if post_progress.get("runtime_status") in {"publishing", "uploading", "published", "needs_review"}:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="任务已进入发布或结果确认阶段，暂不能暂停；请等待结果或转人工确认。",
            )
    try:
        await pause_task(session, task, user, reason=payload.reason)
    except PauseNotAllowed as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    await session.commit()
    await session.refresh(task)
    return task


@router.post("/{task_id}/resume", response_model=TaskRead)
async def resume_task_endpoint(
    task_id: str,
    payload: TaskPauseAction,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> Task:
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    try:
        await resume_task(session, task, user, run_now=payload.run_now)
    except PauseNotAllowed as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    await session.commit()
    await session.refresh(task)
    return task


@router.post("/{task_id}/cancel", response_model=TaskRead)
async def cancel_task(
    task_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> Task:
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    if task.status in TASK_TERMINAL_STATUSES:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Task is already terminal")
    if task.type == "x.post.publish":
        post_progress = _read_post_progress(task.id)
        if post_progress.get("runtime_status") in {"publishing", "published", "needs_review"}:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Task reached the publish or verification stage; wait for the result before stopping it.",
            )
    result = await session.execute(
        update(Task)
        .where(Task.id == task.id, Task.status.not_in(TASK_TERMINAL_STATUSES))
        .values(status=TaskStatus.CANCELLED)
    )
    if result.rowcount != 1:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Task changed before cancellation")
    runtime_result = cancel_task_runtime(task)
    session.add(AuditLog(actor_id=user.id, action="task.cancelled", resource_type="task", resource_id=task.id, metadata_json=runtime_result))
    await session.commit()
    await session.refresh(task)
    return task


@router.post("/{task_id}/publish-drafts", response_model=TaskRead, status_code=status.HTTP_201_CREATED)
async def create_reply_publish_task(
    task_id: str,
    payload: ReplyPublishCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> Task:
    """Create an approval-gated publish task from one completed draft task."""
    source = await session.scalar(select(Task).where(Task.id == task_id))
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source task not found")
    await ensure_resource_access(session, user, source.target_accounts, source.created_by)
    if source.type != "x.reply.draft" or source.status not in {TaskStatus.SUCCESS, "succeeded"}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Source task is not a completed reply draft task")
    invocation = await session.scalar(
        select(ToolInvocation)
        .where(ToolInvocation.task_id == source.id, ToolInvocation.tool_name == "x.reply.draft", ToolInvocation.status == TaskStatus.SUCCESS)
        .order_by(ToolInvocation.created_at.desc())
    )
    if invocation is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Source task has no successful draft result")
    available = (invocation.result_summary or {}).get("data", {}).get("drafts", [])
    available_keys = {
        (str(item.get("account_id", "")), str(item.get("target_post_id", "")))
        for item in available
        if isinstance(item, dict)
    }
    selected = [draft.model_dump() for draft in payload.drafts]
    selected_keys = {(draft["account_id"], draft["target_post_id"]) for draft in selected}
    if len(selected_keys) != len(selected):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Duplicate reply drafts are not allowed")
    missing = selected_keys - available_keys
    if missing:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="A selected draft is not from the source task")
    target_accounts = sorted({draft["account_id"] for draft in selected})
    await ensure_account_access(session, user, target_accounts)
    permission_codes = await effective_permission_codes(session, user.id)
    publish_task = Task(
        type="x.reply.publish",
        status=(
            TaskStatus.PENDING_APPROVAL
            if task_requires_approval("x.reply.publish", dry_run=False)
            else TaskStatus.PENDING
        ),
        created_by=user.id,
        target_accounts=target_accounts,
        params={"source_task_id": source.id, "drafts": selected},
        dry_run=False,
        idempotency_key=payload.idempotency_key,
        permission_snapshot={"codes": list(permission_codes)},
        permission_version=1,
    )
    session.add(publish_task)
    await session.flush()
    if publish_task.status == TaskStatus.PENDING_APPROVAL:
        session.add(ApprovalRequest(task_id=publish_task.id))
    session.add(
        AuditLog(
            actor_id=user.id,
            action="reply_publish.created",
            resource_type="task",
            resource_id=publish_task.id,
            metadata_json={"source_task_id": source.id, "draft_count": len(selected)},
        )
    )
    try:
        await session.commit()
        await session.refresh(publish_task)
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Duplicate idempotency key") from exc
    return publish_task


@router.post("/{task_id}/dispatch", response_model=TaskRead)
async def dispatch_task(
    task_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> Task:
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    await ensure_account_access(session, user, task.target_accounts)
    if task.status not in {TaskStatus.PENDING, TaskStatus.APPROVED}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Task cannot be dispatched from {task.status}")
    if task_requires_approval(task.type, dry_run=task.dry_run) and not await task_has_approved_review(session, task):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Task requires an approved review")
    scheduled_at = task.scheduled_at
    if scheduled_at and scheduled_at.tzinfo is None:
        scheduled_at = scheduled_at.replace(tzinfo=UTC)
    if scheduled_at and scheduled_at > datetime.now(UTC):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Task is scheduled for a future time")
    definition = TOOL_REGISTRY.get(task.type)
    if definition is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tool is not registered")
    if get_emergency_stop()[0]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="External writes are stopped")
    approved_for_worker = await task_has_approved_review(session, task)
    try:
        # Check Redis before claiming the database row. This prevents a task
        # from remaining queued when the broker is already unavailable.
        Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2).ping()
        claim = await session.execute(
            update(Task)
            .where(Task.id == task.id, Task.status.in_([TaskStatus.PENDING, TaskStatus.APPROVED]))
            .values(status=TaskStatus.QUEUED)
        )
        if claim.rowcount != 1:
            await session.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Task changed before dispatch")
        queued = execute_tool.delay(
            task.type,
            task.params,
            {
                "request_id": task.id,
                "task_id": task.id,
                "user_id": user.id,
                "account_id": task.target_accounts[0] if task.target_accounts else None,
                "account_ids": task.target_accounts,
                "dry_run": task.dry_run,
                "approved": approved_for_worker,
                "allow_external_execution": settings.allow_existing_tool_execution,
            },
        )
        task.status = TaskStatus.QUEUED
        task.params = {**(task.params or {}), "celery_task_id": queued.id}
        session.add(
            TaskExecutionEvent(
                task_id=task.id,
                event_type="task.queued",
                status=TaskStatus.QUEUED,
                message="任务已投递到 Celery 队列。",
                payload_json={"celery_task_id": queued.id},
            )
        )
        await session.commit()
    except (OperationalError, RedisError, OSError) as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Worker queue unavailable: {exc}") from exc
    await session.refresh(task)
    return task


@router.post("/{task_id}/confirm-publish", response_model=TaskRead)
async def confirm_publish_result(
    task_id: str,
    payload: PublishConfirmation,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "reviewer")),
) -> Task:
    task = await session.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    if task.type != "x.post.publish" or task.status != TaskStatus.NEEDS_REVIEW:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Task is not awaiting publish confirmation")
    await ensure_account_access(session, user, task.target_accounts)
    content_id = str((task.params or {}).get("content_id", "")).strip()
    content = await session.get(ContentItem, content_id) if content_id else None
    if content is not None:
        content.status = "published"
    if not task.params.get("metrics_recorded"):
        account_id = str((task.target_accounts or [""])[0]).strip()
        if account_id:
            metric_date = datetime.now(UTC).date().isoformat()
            metric = await session.scalar(
                select(MetricsDaily).where(
                    MetricsDaily.account_id == account_id,
                    MetricsDaily.metric_date == metric_date,
                )
            )
            if metric is None:
                session.add(MetricsDaily(account_id=account_id, metric_date=metric_date, posts=1))
            else:
                metric.posts += 1
            task.params = {**task.params, "metrics_recorded": True}
    task.status = TaskStatus.SUCCESS
    task.last_error = None
    session.add(
        AuditLog(
            actor_id=user.id,
            action="publish.confirmed",
            resource_type="task",
            resource_id=task.id,
            metadata_json={"content_id": content_id, "post_url": payload.post_url, "note": payload.note},
        )
    )
    await session.commit()
    await session.refresh(task)
    return task


@router.post("/{task_id}/retry", response_model=TaskRead)
async def retry_task(
    task_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> Task:
    task = await session.scalar(select(Task).where(Task.id == task_id))
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    if task.status not in {TaskStatus.FAILED, TaskStatus.PARTIAL_SUCCESS}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only failed or partially completed tasks can be retried")
    if task.retry_count >= settings.max_task_retries:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Task retry limit reached")
    await ensure_account_access(session, user, task.target_accounts)
    task.retry_count += 1
    task.last_error = None
    task.params = {key: value for key, value in task.params.items() if key != "celery_task_id"}
    task.status = TaskStatus.PENDING
    session.add(
        AuditLog(
            actor_id=user.id,
            action="task.retried",
            resource_type="task",
            resource_id=task.id,
            metadata_json={"retry_count": task.retry_count},
        )
    )
    await session.commit()
    await session.refresh(task)
    return task
