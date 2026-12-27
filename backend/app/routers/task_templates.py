"""Reusable operator task templates and recurring schedule controls."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import (
    accessible_account_ids,
    ensure_account_access,
    ensure_resource_access,
    has_full_account_scope,
)
from app.core.statuses import TASK_TERMINAL_STATUSES, TaskStatus
from app.deps import current_user, db_session
from app.models import ApprovalRequest, AuditLog, Task, TaskTemplate, User
from app.routers.tasks import MANUAL_TASK_TYPES
from app.schemas import (
    TaskPauseAction,
    TaskRead,
    TaskTemplateCreate,
    TaskTemplateRead,
    TaskTemplateUpdate,
)
from app.services.approval_policy import task_requires_approval
from app.services.locks import (
    AccountLockError,
    release_distributed_lock,
    try_acquire_distributed_lock,
)
from app.services.task_control import cancel_task_runtime
from app.services.task_lifecycle import transition_task
from app.services.task_pause import PauseNotAllowed, pause_template, resume_template
from app.services.task_scheduling import find_template_task_conflict

router = APIRouter(prefix="/task-templates", tags=["task-templates"])


async def _cancel_template_tasks(template: TaskTemplate, session: AsyncSession, user: User) -> int:
    tasks = list((await session.scalars(select(Task))).all())
    cancelled = 0
    for task in tasks:
        if str((task.params or {}).get("template_id", "")) != template.id or task.status in TASK_TERMINAL_STATUSES:
            continue
        runtime_result = cancel_task_runtime(task)
        transition_task(task, TaskStatus.CANCELLED, reason="template cancelled")
        task.last_error = "Cancelled because the task template was paused, deleted, or reconfigured"
        session.add(AuditLog(actor_id=user.id, action="task.cancelled", resource_type="task", resource_id=task.id, metadata_json={"template_id": template.id, **runtime_result}))
        cancelled += 1
    return cancelled


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _validate_schedule(schedule_type: str, raw_config: dict[str, object], next_run_at: datetime | None) -> tuple[dict[str, object], datetime | None]:
    config = dict(raw_config or {})
    next_at = _utc(next_run_at)
    if schedule_type == "manual":
        return {}, None
    if next_at is None:
        next_at = datetime.now(UTC)
    if schedule_type == "once":
        return {}, next_at
    if schedule_type == "interval":
        try:
            minutes = int(config.get("interval_minutes", 60))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="interval_minutes must be an integer") from exc
        if not 1 <= minutes <= 10080:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="interval_minutes must be between 1 and 10080")
        return {"interval_minutes": minutes}, next_at
    time_value = str(config.get("time", "09:00")).strip()
    try:
        hour, minute = (int(part) for part in time_value.split(":", 1))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="time must use HH:MM") from exc
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="time must use HH:MM")
    normalized: dict[str, object] = {"time": f"{hour:02d}:{minute:02d}"}
    if schedule_type == "weekly":
        try:
            weekday = int(config.get("weekday", 0))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="weekday must be an integer from 0 to 6") from exc
        if not 0 <= weekday <= 6:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="weekday must be an integer from 0 to 6")
        normalized["weekday"] = weekday
    return normalized, next_at


def _advance(
    schedule_type: str, config: dict[str, object], current: datetime, timezone_name: str = ""
) -> datetime | None:
    from app.services.task_scheduling import advance_schedule

    return advance_schedule(schedule_type, config, current, timezone_name)


async def _owned(template_id: str, session: AsyncSession, user: User) -> TaskTemplate:
    template = await session.scalar(select(TaskTemplate).where(TaskTemplate.id == template_id))
    if template is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task template not found")
    await ensure_resource_access(session, user, template.target_accounts, template.created_by)
    return template


def _task_from_template(template: TaskTemplate, user: User, *, run_at: datetime) -> Task:
    task = Task(
        type=template.type,
        status=(
            TaskStatus.PENDING_APPROVAL
            if task_requires_approval(template.type, dry_run=template.dry_run)
            else TaskStatus.PENDING
        ),
        created_by=user.id,
        target_accounts=list(template.target_accounts or []),
        params={**(template.params or {}), "template_id": template.id, "template_run_at": run_at.isoformat()},
        dry_run=template.dry_run,
        scheduled_at=run_at,
        idempotency_key=f"template:{template.id}:{run_at.isoformat()}",
    )
    return task


@router.get("", response_model=list[TaskTemplateRead])
async def list_templates(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[TaskTemplate]:
    result = await session.scalars(
        select(TaskTemplate).order_by(TaskTemplate.updated_at.desc()).limit(100)
    )
    templates = list(result.all())
    allowed_accounts = await accessible_account_ids(session, user)
    full_scope = await has_full_account_scope(session, user)
    return [
        template
        for template in templates
        if (
            set(template.target_accounts or []).issubset(allowed_accounts)
            if template.target_accounts
            else template.created_by == user.id or full_scope
        )
    ]


@router.post("", response_model=TaskTemplateRead, status_code=status.HTTP_201_CREATED)
async def create_template(
    payload: TaskTemplateCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> TaskTemplate:
    if payload.type not in MANUAL_TASK_TYPES:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Only the three operator task types can be templated")
    await ensure_account_access(session, user, payload.target_accounts)
    config, next_at = _validate_schedule(payload.schedule_type, payload.schedule_config, payload.next_run_at)
    template = TaskTemplate(
        name=payload.name.strip(),
        type=payload.type,
        created_by=user.id,
        target_accounts=payload.target_accounts,
        params=payload.params,
        dry_run=False,
        schedule_type=payload.schedule_type,
        schedule_config=config,
        next_run_at=next_at if payload.enabled else None,
        enabled=payload.enabled,
    )
    session.add(template)
    await session.flush()
    session.add(AuditLog(actor_id=user.id, action="task_template.created", resource_type="task_template", resource_id=template.id, metadata_json={"type": template.type, "schedule_type": template.schedule_type}))
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Task template could not be saved") from exc
    await session.refresh(template)
    return template


@router.patch("/{template_id}", response_model=TaskTemplateRead)
async def update_template(
    template_id: str,
    payload: TaskTemplateUpdate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> TaskTemplate:
    template = await _owned(template_id, session, user)
    updates = payload.model_dump(exclude_unset=True)
    if template.enabled and any(key != "enabled" for key in updates):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Pause the task before editing its configuration")
    schedule_type = str(updates.get("schedule_type", template.schedule_type))
    schedule_config = updates.get("schedule_config", template.schedule_config)
    schedule_changed = "schedule_type" in updates or "schedule_config" in updates
    enabling = updates.get("enabled") is True and not template.enabled
    next_run_at = updates.get("next_run_at", None if schedule_changed else template.next_run_at)
    config, next_at = _validate_schedule(schedule_type, schedule_config, next_run_at)
    if (schedule_changed or enabling) and "next_run_at" not in updates and updates.get("enabled", template.enabled):
        next_at = _advance(schedule_type, config, datetime.now(UTC), template.schedule_timezone)
    if "target_accounts" in updates:
        await ensure_account_access(session, user, updates["target_accounts"])
    if "name" in updates:
        updates["name"] = str(updates["name"]).strip()
    updates["dry_run"] = False
    updates.update({"schedule_type": schedule_type, "schedule_config": config, "next_run_at": next_at if updates.get("enabled", template.enabled) else None})
    cancelled = await _cancel_template_tasks(template, session, user) if updates else 0
    for key, value in updates.items():
        setattr(template, key, value)
    session.add(AuditLog(actor_id=user.id, action="task_template.updated", resource_type="task_template", resource_id=template.id, metadata_json={"fields": sorted(updates), "cancelled_tasks": cancelled}))
    await session.commit()
    await session.refresh(template)
    return template


@router.post("/{template_id}/run", response_model=TaskRead, status_code=status.HTTP_201_CREATED)
async def run_template(
    template_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> Task:
    template = await _owned(template_id, session, user)
    try:
        dispatch_lock = try_acquire_distributed_lock("template_dispatch", ttl_seconds=60)
    except AccountLockError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="任务调度服务暂时不可用") from exc
    if dispatch_lock is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="调度器正在处理任务，请稍后重试")
    try:
        conflict = await find_template_task_conflict(session, template)
        if conflict is not None:
            reason = "该任务已有执行记录正在运行" if conflict.reason == "template_active" else "目标账号正在执行其他浏览器任务"
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{reason}（任务 {conflict.task.id}）",
            )
        run_at = datetime.now(UTC)
        task = _task_from_template(template, user, run_at=run_at)
        session.add(task)
        await session.flush()
        if task.status == TaskStatus.PENDING_APPROVAL:
            session.add(ApprovalRequest(task_id=task.id))
        template.last_run_at = run_at
        session.add(AuditLog(actor_id=user.id, action="task_template.run", resource_type="task_template", resource_id=template.id, metadata_json={"task_id": task.id}))
        await session.commit()
        await session.refresh(task)
        return task
    finally:
        release_distributed_lock(dispatch_lock)


@router.post("/{template_id}/pause", response_model=TaskTemplateRead)
async def pause_template_endpoint(
    template_id: str,
    payload: TaskPauseAction,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> TaskTemplate:
    """Pause future materialization; already-created tasks keep their lifecycle."""
    template = await _owned(template_id, session, user)
    try:
        await pause_template(session, template, user, reason=payload.reason)
    except PauseNotAllowed as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    await session.commit()
    await session.refresh(template)
    return template


@router.post("/{template_id}/resume", response_model=TaskTemplateRead)
async def resume_template_endpoint(
    template_id: str,
    payload: TaskPauseAction,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> TaskTemplate:
    template = await _owned(template_id, session, user)
    try:
        await resume_template(session, template, user, run_now=payload.run_now)
    except PauseNotAllowed as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    await session.commit()
    await session.refresh(template)
    return template


@router.delete("/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_template(
    template_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> None:
    template = await _owned(template_id, session, user)
    cancelled = await _cancel_template_tasks(template, session, user)
    session.add(AuditLog(actor_id=user.id, action="task_template.deleted", resource_type="task_template", resource_id=template.id, metadata_json={"cancelled_tasks": cancelled}))
    await session.delete(template)
    await session.commit()
