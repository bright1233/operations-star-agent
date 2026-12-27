from app.core.statuses import (
    TASK_ACTIVE_STATUSES,
    TASK_DISPATCHABLE_STATUSES,
    TASK_TERMINAL_STATUSES,
    TaskStatus,
)


def test_task_status_sets_are_disjoint_and_cover_lifecycle() -> None:
    assert TASK_TERMINAL_STATUSES.isdisjoint(TASK_DISPATCHABLE_STATUSES)
    assert TASK_TERMINAL_STATUSES.isdisjoint(TASK_ACTIVE_STATUSES - TASK_DISPATCHABLE_STATUSES)
    assert TaskStatus.PENDING in TASK_DISPATCHABLE_STATUSES
    assert TaskStatus.SUCCESS in TASK_TERMINAL_STATUSES
