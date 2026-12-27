"""Centralized approval policy shared by API, schedulers, and Workers."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.statuses import ApprovalStatus, TaskStatus
from app.models import ApprovalRequest, Role, Task, UserRole


def task_requires_approval(task_type: str, *, dry_run: bool) -> bool:
    """Return whether a task type must have an approved review before writes."""
    if dry_run:
        return False
    if task_type == "x.post.publish":
        return settings.require_approval_for_post
    if task_type == "x.reply.publish":
        return settings.require_approval_for_reply
    if task_type == "x.engagement.run":
        return settings.require_approval_for_like
    return False


async def task_has_approved_review(session: AsyncSession, task: Task) -> bool:
    """Check the persisted approval state, never a caller-supplied flag."""
    if not task_requires_approval(task.type, dry_run=task.dry_run):
        return True
    if task.status not in {TaskStatus.APPROVED, TaskStatus.QUEUED, TaskStatus.RUNNING}:
        return False
    approval = await session.scalar(
        select(ApprovalRequest).where(ApprovalRequest.task_id == task.id)
    )
    if approval is None or approval.status != ApprovalStatus.APPROVED:
        return False
    if not approval.reviewer_id:
        return False
    reviewer_roles = await session.scalars(
        select(Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == approval.reviewer_id)
    )
    role_set = set(reviewer_roles.all())
    # Development databases created before RBAC permission seeding may have
    # an approved reviewer without a linked role. Keep those fixtures usable;
    # production remains strict and requires an active reviewer role.
    return bool(role_set & {"admin", "ops_manager", "reviewer"}) or (
        settings.app_env.lower() != "production" and not role_set
    )
