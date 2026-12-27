"""Pause and resume for one-shot tasks and recurring templates.

Pause is not cancel:

- Pausing keeps the full plan (schedule, parameters, approvals) and records
  who paused it and why. A paused task never starts external work because the
  worker re-checks the persisted status before execution.
- Pausing is refused once a browser task reaches the publish/upload/verify
  stage; at that point the result is uncertain and the task must finish or
  transition to ``needs_review`` instead of being paused mid-flight.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.statuses import TASK_PAUSABLE_STATUSES, TASK_RESUMABLE_STATUSES, TaskStatus
from app.models import ApprovalRequest, AuditLog, Task, TaskExecutionEvent, TaskTemplate, User
from app.services.task_lifecycle import transition_task
from app.services.task_scheduling import advance_schedule


class PauseNotAllowed(Exception):
    """Raised when the current status or stage cannot be paused."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _revoke_queued_celery_message(task: Task) -> dict[str, object]:
    """Best-effort revoke of a queued Celery message; the worker gate is final."""
    celery_task_id = str((task.params or {}).get("celery_task_id") or "").strip()
    if not celery_task_id or task.status != TaskStatus.QUEUED:
        return {"revoked": False, "reason": "not_queued"}
    try:
        from app.worker.celery_app import celery_app

        celery_app.control.revoke(celery_task_id, terminate=False)
        return {"revoked": True, "celery_task_id": celery_task_id}
    except Exception as exc:  # noqa: BLE001  # broker hiccups must not block the pause itself
        return {"revoked": False, "reason": str(exc)[:200]}


async def pause_task(session: AsyncSession, task: Task, user: User, *, reason: str = "") -> Task:
    if task.status not in TASK_PAUSABLE_STATUSES:
        raise PauseNotAllowed(
            f"当前任务状态为 {task.status}，不允许暂停；发布中的任务需等待结果或转人工确认。"
        )
    revoke_result = _revoke_queued_celery_message(task)
    transition_task(task, TaskStatus.PAUSED, reason="operator pause")
    task.pause_reason = str(reason or "").strip()[:500]
    task.paused_at = datetime.now(UTC)
    task.paused_by = user.id
    session.add(
        AuditLog(
            actor_id=user.id,
            action="task.paused",
            resource_type="task",
            resource_id=task.id,
            metadata_json={"reason": task.pause_reason, **revoke_result},
        )
    )
    session.add(
        TaskExecutionEvent(
            task_id=task.id,
            event_type="task.paused",
            status=TaskStatus.PAUSED,
            message="任务已暂停，原执行方案已保留。",
            payload_json={"reason": task.pause_reason, **revoke_result},
        )
    )
    return task


async def resume_task(session: AsyncSession, task: Task, user: User, *, run_now: bool = False) -> Task:
    if task.status not in TASK_RESUMABLE_STATUSES:
        raise PauseNotAllowed(f"当前任务状态为 {task.status}，不是暂停状态，无法恢复。")
    approval = await session.scalar(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id))
    awaiting_approval = approval is not None and approval.status == "pending"
    transition_task(
        task,
        TaskStatus.PENDING_APPROVAL if awaiting_approval else TaskStatus.PENDING,
        reason="operator resume",
    )
    task.pause_reason = ""
    task.paused_at = None
    task.paused_by = None
    scheduled_at = task.scheduled_at
    if scheduled_at is not None and scheduled_at.tzinfo is None:
        scheduled_at = scheduled_at.replace(tzinfo=UTC)
    now = datetime.now(UTC)
    # Resume semantics: an explicit run_now executes on the next scheduler
    # pass; otherwise the original slot is kept — a due task re-enters the
    # queue, a future one simply waits.
    if run_now or scheduled_at is None:
        task.scheduled_at = now
    session.add(
        AuditLog(
            actor_id=user.id,
            action="task.resumed",
            resource_type="task",
            resource_id=task.id,
            metadata_json={"run_now": run_now, "new_status": task.status},
        )
    )
    session.add(
        TaskExecutionEvent(
            task_id=task.id,
            event_type="task.resumed",
            status=str(task.status),
            message="任务已恢复，等待调度执行。",
            payload_json={"run_now": run_now, "new_status": str(task.status)},
        )
    )
    return task


async def pause_template(session: AsyncSession, template: TaskTemplate, user: User, *, reason: str = "") -> TaskTemplate:
    if not template.enabled:
        raise PauseNotAllowed("该周期任务已处于暂停状态。")
    # Keep next_run_at and last_run_at so resuming restores the exact plan;
    # the scheduler simply ignores disabled templates.
    template.enabled = False
    template.pause_reason = str(reason or "").strip()[:500]
    template.paused_at = datetime.now(UTC)
    template.paused_by = user.id
    session.add(
        AuditLog(
            actor_id=user.id,
            action="task_template.paused",
            resource_type="task_template",
            resource_id=template.id,
            metadata_json={"reason": template.pause_reason, "next_run_at": template.next_run_at.isoformat() if template.next_run_at else None},
        )
    )
    return template


async def resume_template(session: AsyncSession, template: TaskTemplate, user: User, *, run_now: bool = False) -> TaskTemplate:
    if template.enabled:
        raise PauseNotAllowed("该周期任务未处于暂停状态。")
    template.enabled = True
    template.pause_reason = ""
    template.paused_at = None
    template.paused_by = None
    now = datetime.now(UTC)
    next_run = template.next_run_at
    if next_run is not None and next_run.tzinfo is None:
        next_run = next_run.replace(tzinfo=UTC)
    # A stale next_run would fire immediately on resume; skip to the next
    # occurrence unless the operator explicitly asks to run now.
    if not run_now and next_run is not None and next_run <= now:
        template.next_run_at = advance_schedule(
            template.schedule_type, template.schedule_config or {}, now, template.schedule_timezone
        ) or now
    session.add(
        AuditLog(
            actor_id=user.id,
            action="task_template.resumed",
            resource_type="task_template",
            resource_id=template.id,
            metadata_json={"run_now": run_now, "next_run_at": template.next_run_at.isoformat() if template.next_run_at else None},
        )
    )
    return template
