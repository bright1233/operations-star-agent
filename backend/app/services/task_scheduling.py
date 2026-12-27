from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.statuses import TaskStatus
from app.models import AuditLog, Task, TaskTemplate

EXECUTION_ACTIVE_STATUSES = frozenset(
    {
        TaskStatus.PENDING,
        TaskStatus.APPROVED,
        TaskStatus.QUEUED,
        TaskStatus.RUNNING,
    }
)

DEFAULT_SCHEDULE_TIMEZONE = "Asia/Shanghai"


def safe_zone(timezone_name: str) -> ZoneInfo | None:
    """Resolve a business timezone; unknown names fall back to None."""
    name = str(timezone_name or "").strip()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return None


def advance_schedule(
    schedule_type: str,
    config: dict[str, object],
    current: datetime,
    timezone_name: str = "",
) -> datetime | None:
    """Advance a schedule to its next occurrence in the business timezone.

    ``ZoneInfo`` recomputes the UTC offset per date, so daylight saving is
    handled instead of relying on a fixed UTC offset.
    """
    if schedule_type in {"manual", "once"}:
        return None
    if schedule_type == "interval":
        return current + timedelta(minutes=int(config["interval_minutes"]))
    hour, minute = (int(part) for part in str(config["time"]).split(":"))
    zone = safe_zone(timezone_name) or ZoneInfo(DEFAULT_SCHEDULE_TIMEZONE)
    local_current = current.astimezone(zone)
    candidate = local_current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if schedule_type == "daily":
        return (candidate + timedelta(days=1 if candidate <= local_current else 0)).astimezone(UTC)
    target_weekday = int(config["weekday"])
    days_ahead = (target_weekday - candidate.weekday()) % 7
    if days_ahead == 0 and candidate <= local_current:
        days_ahead = 7
    return (candidate + timedelta(days=days_ahead)).astimezone(UTC)


@dataclass(frozen=True)
class TaskConflict:
    task: Task
    reason: str


async def find_template_task_conflict(
    session: AsyncSession,
    template: TaskTemplate,
) -> TaskConflict | None:
    active_tasks = list(
        (
            await session.scalars(
                select(Task)
                .where(Task.status.in_(EXECUTION_ACTIVE_STATUSES))
                .order_by(Task.created_at.desc())
            )
        ).all()
    )
    template_accounts = {str(account_id) for account_id in template.target_accounts or []}
    for task in active_tasks:
        if str((task.params or {}).get("template_id", "")) == template.id:
            return TaskConflict(task=task, reason="template_active")
        task_accounts = {str(account_id) for account_id in task.target_accounts or []}
        if template_accounts.intersection(task_accounts):
            return TaskConflict(task=task, reason="account_active")
    return None


async def archive_duplicate_dispatch_failures(session: AsyncSession) -> int:
    failures = list(
        (
            await session.scalars(
                select(Task).where(
                    Task.status == TaskStatus.FAILED,
                    Task.last_error.like("Account % is already running"),
                )
            )
        ).all()
    )
    if not failures:
        return 0
    tasks = list((await session.scalars(select(Task).order_by(Task.created_at.desc()))).all())
    archived = 0
    for failed in failures:
        template_id = str((failed.params or {}).get("template_id", ""))
        failed_accounts = {str(account_id) for account_id in failed.target_accounts or []}
        if not template_id or not failed_accounts:
            continue
        matching_task = next(
            (
                task
                for task in tasks
                if task.id != failed.id
                and str((task.params or {}).get("template_id", "")) == template_id
                and failed_accounts.intersection({str(account_id) for account_id in task.target_accounts or []})
                and abs(task.created_at - failed.created_at) <= timedelta(minutes=2)
                and " is already running" not in str(task.last_error or "")
            ),
            None,
        )
        if matching_task is None:
            continue
        original_error = str(failed.last_error or "")
        failed.status = TaskStatus.CANCELLED
        failed.last_error = "Duplicate dispatch skipped because another task was already active"
        failed.params = {
            **(failed.params or {}),
            "exclude_from_operations_stats": True,
            "history_classification": "scheduler_duplicate",
            "scheduler_duplicate_of": matching_task.id,
            "scheduler_duplicate_original_error": original_error,
        }
        session.add(
            AuditLog(
                actor_id=failed.created_by,
                action="task.scheduler_duplicate_archived",
                resource_type="task",
                resource_id=failed.id,
                metadata_json={"active_task_id": matching_task.id, "template_id": template_id},
            )
        )
        archived += 1
    return archived
