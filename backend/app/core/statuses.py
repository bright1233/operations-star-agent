"""Canonical lifecycle values shared by API, workers and persistence code."""

from enum import StrEnum


class UserStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class AccountStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    AUTH_EXPIRED = "auth_expired"
    RESTRICTED = "restricted"
    DISABLED = "disabled"


class ContentStatus(StrEnum):
    DRAFT = "draft"
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"
    FAILED = "failed"
    ARCHIVED = "archived"


class TaskStatus(StrEnum):
    PENDING = "pending"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    PAUSED = "paused"
    PAUSE_REQUESTED = "pause_requested"
    QUEUED = "queued"
    RUNNING = "running"
    NEEDS_REVIEW = "needs_review"
    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    CHANGES_REQUESTED = "changes_requested"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CHANGES_REQUESTED = "changes_requested"


class AgentRunStatus(StrEnum):
    PLANNED = "planned"
    PENDING_APPROVAL = "pending_approval"
    CONFIRMED = "confirmed"
    RESUMED = "resumed"
    COMPLETED = "completed"
    FAILED = "failed"
    REJECTED = "rejected"


class AnalysisRunStatus(StrEnum):
    CREATED = "created"
    QUEUED = "queued"
    IMPORTING = "importing"
    COMPLETED = "completed"
    FAILED = "failed"


TASK_TERMINAL_STATUSES = frozenset(
    {
        TaskStatus.SUCCESS,
        TaskStatus.PARTIAL_SUCCESS,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
        TaskStatus.REJECTED,
    }
)
TASK_DISPATCHABLE_STATUSES = frozenset({TaskStatus.PENDING, TaskStatus.APPROVED})
TASK_ACTIVE_STATUSES = frozenset(
    {
        TaskStatus.PENDING,
        TaskStatus.PENDING_APPROVAL,
        TaskStatus.APPROVED,
        TaskStatus.PAUSED,
        TaskStatus.PAUSE_REQUESTED,
        TaskStatus.QUEUED,
        TaskStatus.RUNNING,
        TaskStatus.NEEDS_REVIEW,
        TaskStatus.CHANGES_REQUESTED,
    }
)

# A paused task is not terminal: it keeps its configuration and can be resumed.
# Pausing is only offered before the external tool starts publishing work; the
# publish/upload/verify stages must finish or transition to needs_review.
TASK_PAUSABLE_STATUSES = frozenset(
    {
        TaskStatus.PENDING,
        TaskStatus.PENDING_APPROVAL,
        TaskStatus.APPROVED,
        TaskStatus.QUEUED,
    }
)
TASK_RESUMABLE_STATUSES = frozenset({TaskStatus.PAUSED})

# Unified lifecycle transitions. API endpoints and workers must consult this
# map instead of hand-picking status sets so the task center, approvals and
# the scheduler agree on what can happen next.
TASK_STATUS_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.PENDING: frozenset(
        {TaskStatus.PENDING_APPROVAL, TaskStatus.APPROVED, TaskStatus.QUEUED, TaskStatus.PAUSED, TaskStatus.CANCELLED}
    ),
    TaskStatus.PENDING_APPROVAL: frozenset(
        {TaskStatus.APPROVED, TaskStatus.REJECTED, TaskStatus.CHANGES_REQUESTED, TaskStatus.PAUSED, TaskStatus.CANCELLED}
    ),
    TaskStatus.APPROVED: frozenset({TaskStatus.QUEUED, TaskStatus.PAUSED, TaskStatus.CANCELLED}),
    TaskStatus.PAUSED: frozenset(
        {TaskStatus.PENDING, TaskStatus.PENDING_APPROVAL, TaskStatus.APPROVED, TaskStatus.QUEUED, TaskStatus.CANCELLED}
    ),
    TaskStatus.PAUSE_REQUESTED: frozenset(
        {TaskStatus.PAUSED, TaskStatus.RUNNING, TaskStatus.NEEDS_REVIEW, TaskStatus.CANCELLED}
    ),
    # A broker/runner may return an ambiguous external result before the
    # database claim is visible locally; preserve the safety boundary by
    # allowing that queued task to enter manual review directly.
    TaskStatus.QUEUED: frozenset(
        {TaskStatus.RUNNING, TaskStatus.PAUSED, TaskStatus.CANCELLED, TaskStatus.NEEDS_REVIEW}
    ),
    TaskStatus.RUNNING: frozenset(
        {TaskStatus.PENDING, TaskStatus.SUCCESS, TaskStatus.PARTIAL_SUCCESS, TaskStatus.FAILED, TaskStatus.NEEDS_REVIEW, TaskStatus.PAUSE_REQUESTED, TaskStatus.CANCELLED}
    ),
    TaskStatus.NEEDS_REVIEW: frozenset({TaskStatus.SUCCESS, TaskStatus.PAUSED, TaskStatus.CANCELLED}),
    TaskStatus.CHANGES_REQUESTED: frozenset(
        {TaskStatus.PENDING_APPROVAL, TaskStatus.PAUSED, TaskStatus.CANCELLED}
    ),
}


def task_status_allows_transition(current: TaskStatus, target: TaskStatus) -> bool:
    allowed = TASK_STATUS_TRANSITIONS.get(current)
    if allowed is None:
        return target in TASK_TERMINAL_STATUSES
    return target in allowed or target in TASK_TERMINAL_STATUSES
