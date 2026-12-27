"""Single source of truth for task lifecycle transitions."""

from __future__ import annotations

from app.core.metrics import TASK_TRANSITIONS
from app.core.statuses import TaskStatus, task_status_allows_transition
from app.models import Task


class TaskTransitionError(ValueError):
    """Raised when an API or Worker attempts an invalid status transition."""


def transition_task(task: Task, target: TaskStatus, *, reason: str = "") -> bool:
    """Apply a validated task transition and return whether it changed state."""

    current = TaskStatus(str(task.status))
    target = TaskStatus(str(target))
    if current == target:
        TASK_TRANSITIONS.labels(from_status=str(current), to_status=str(target), result="noop").inc()
        return False
    if not task_status_allows_transition(current, target):
        TASK_TRANSITIONS.labels(from_status=str(current), to_status=str(target), result="rejected").inc()
        suffix = f" ({reason})" if reason else ""
        raise TaskTransitionError(f"Task {task.id} cannot transition {current} -> {target}{suffix}")
    task.status = target
    TASK_TRANSITIONS.labels(from_status=str(current), to_status=str(target), result="applied").inc()
    return True


def assert_task_transition(current: TaskStatus | str, target: TaskStatus | str) -> None:
    """Validate a database conditional update before it is issued."""

    source = TaskStatus(str(current))
    destination = TaskStatus(str(target))
    if source != destination and not task_status_allows_transition(source, destination):
        raise TaskTransitionError(f"Task cannot transition {source} -> {destination}")
