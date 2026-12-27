import pytest

from app.core.statuses import TaskStatus
from app.models import Task
from app.services.task_lifecycle import TaskTransitionError, transition_task


def _task(status: TaskStatus) -> Task:
    task = Task(type="x.post.publish", created_by="user", status=status)
    task.id = "task-1"
    return task


def test_transition_task_accepts_valid_transition():
    task = _task(TaskStatus.PENDING)
    assert transition_task(task, TaskStatus.PAUSED)
    assert task.status == TaskStatus.PAUSED


def test_transition_task_rejects_invalid_transition():
    task = _task(TaskStatus.SUCCESS)
    with pytest.raises(TaskTransitionError):
        transition_task(task, TaskStatus.RUNNING)
