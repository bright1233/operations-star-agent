from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import ensure_resource_access, require_roles, user_role_names
from app.core.statuses import ApprovalStatus, ContentStatus, TaskStatus
from app.deps import current_user, db_session
from app.models import ApprovalRequest, AuditLog, ContentItem, Task, ToolInvocation, User
from app.schemas import (
    ApprovalDecision,
    ApprovalDetailRead,
    ApprovalRead,
    ReplyDraftTextUpdateRequest,
)
from app.services.task_lifecycle import transition_task

router = APIRouter(prefix="/approvals", tags=["approvals"])


@router.get("", response_model=list[ApprovalRead])
async def list_approvals(
    session: AsyncSession = Depends(db_session), user: User = Depends(require_roles("admin", "ops_manager", "reviewer"))
) -> list[ApprovalRequest]:
    result = await session.scalars(
        select(ApprovalRequest)
        .where(ApprovalRequest.status.in_([ApprovalStatus.PENDING, ApprovalStatus.CHANGES_REQUESTED]))
        .order_by(ApprovalRequest.created_at)
    )
    visible: list[ApprovalRequest] = []
    for approval in result.all():
        task = await session.get(Task, approval.task_id)
        if task is None:
            continue
        try:
            await ensure_resource_access(session, user, task.target_accounts, task.created_by)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_404_NOT_FOUND:
                continue
            raise
        visible.append(approval)
    return visible


@router.get("/{approval_id}/detail", response_model=ApprovalDetailRead)
async def approval_detail(
    approval_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "reviewer")),
) -> dict:
    approval = await session.get(ApprovalRequest, approval_id)
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found")
    task = await session.get(Task, approval.task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    result = await session.scalars(
        select(ToolInvocation)
        .where(ToolInvocation.task_id == task.id)
        .order_by(ToolInvocation.created_at.desc())
    )
    return {"approval": approval, "task": task, "invocations": list(result.all()), **approval.__dict__}


@router.patch("/{approval_id}/drafts", response_model=ApprovalDetailRead)
async def update_reply_drafts(
    approval_id: str,
    payload: ReplyDraftTextUpdateRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "reviewer")),
) -> dict:
    approval = await session.get(ApprovalRequest, approval_id)
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found")
    if approval.status not in {ApprovalStatus.PENDING, ApprovalStatus.CHANGES_REQUESTED}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Approval is already decided")
    task = await session.get(Task, approval.task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    if task.type != "x.reply.publish":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Approval does not contain reply drafts")
    current = task.params.get("drafts", [])
    if not isinstance(current, list):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Reply drafts are unavailable")
    updates = {(item.account_id, item.target_post_id): item for item in payload.drafts}
    if len(updates) != len(payload.drafts):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Duplicate draft keys are not allowed")
    current_keys = {
        (str(item.get("account_id", "")), str(item.get("target_post_id", "")))
        for item in current
        if isinstance(item, dict)
    }
    if set(updates) != current_keys:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Draft selection cannot change during review")
    updated = []
    for item in current:
        key = (str(item.get("account_id", "")), str(item.get("target_post_id", "")))
        change = updates[key]
        updated.append({**item, "english": change.english, "chinese": change.chinese})
    task.params = {**task.params, "drafts": updated}
    session.add(
        AuditLog(
            actor_id=user.id,
            action="reply_publish.drafts_edited",
            resource_type="task",
            resource_id=task.id,
            metadata_json={"draft_count": len(updated)},
        )
    )
    await session.commit()
    await session.refresh(approval)
    result = await session.scalars(
        select(ToolInvocation)
        .where(ToolInvocation.task_id == task.id)
        .order_by(ToolInvocation.created_at.desc())
    )
    return {"approval": approval, "task": task, "invocations": list(result.all()), **approval.__dict__}


async def decide(
    approval_id: str,
    decision: str,
    payload: ApprovalDecision,
    session: AsyncSession,
    user: User,
) -> ApprovalRequest:
    approval = await session.get(ApprovalRequest, approval_id)
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found")
    if approval.status != ApprovalStatus.PENDING:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Approval is already decided")
    task = await session.get(Task, approval.task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    approval.status = decision
    approval.reviewer_id = user.id
    approval.review_note = payload.note
    transition_task(
        task,
        TaskStatus.APPROVED if decision == ApprovalStatus.APPROVED else TaskStatus.REJECTED,
        reason=f"approval {decision}",
    )
    if task.type == "content.review":
        content_id = str(task.params.get("content_id", ""))
        content = await session.get(ContentItem, content_id)
        if content is not None:
            content.status = ContentStatus.APPROVED if decision == ApprovalStatus.APPROVED else ContentStatus.DRAFT
    session.add(AuditLog(actor_id=user.id, action=f"approval.{decision}", resource_type="task", resource_id=task.id, metadata_json={"note": payload.note}))
    await session.commit()
    await session.refresh(approval)
    return approval


async def request_changes(
    approval_id: str,
    payload: ApprovalDecision,
    session: AsyncSession,
    user: User,
) -> ApprovalRequest:
    """Return a review item to its creator without making it terminal."""
    if not payload.note.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A change request must include a review note",
        )
    approval = await session.get(ApprovalRequest, approval_id)
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found")
    if approval.status not in {ApprovalStatus.PENDING, ApprovalStatus.CHANGES_REQUESTED}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Approval is already decided")
    task = await session.get(Task, approval.task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    approval.status = ApprovalStatus.CHANGES_REQUESTED
    approval.reviewer_id = user.id
    approval.review_note = payload.note
    transition_task(task, TaskStatus.CHANGES_REQUESTED, reason="review requested changes")
    if task.type == "content.review":
        content_id = str(task.params.get("content_id", ""))
        content = await session.get(ContentItem, content_id)
        if content is not None:
            content.status = ContentStatus.DRAFT
    session.add(
        AuditLog(
            actor_id=user.id,
            action="approval.changes_requested",
            resource_type="task",
            resource_id=task.id,
            metadata_json={"note": payload.note},
        )
    )
    await session.commit()
    await session.refresh(approval)
    return approval


@router.post("/{approval_id}/approve", response_model=ApprovalRead)
async def approve(
    approval_id: str,
    payload: ApprovalDecision,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "reviewer")),
) -> ApprovalRequest:
    return await decide(approval_id, "approved", payload, session, user)


@router.post("/{approval_id}/reject", response_model=ApprovalRead)
async def reject(
    approval_id: str,
    payload: ApprovalDecision,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "reviewer")),
) -> ApprovalRequest:
    return await decide(approval_id, "rejected", payload, session, user)


@router.post("/{approval_id}/request-change", response_model=ApprovalRead)
async def request_change(
    approval_id: str,
    payload: ApprovalDecision,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "reviewer")),
) -> ApprovalRequest:
    return await request_changes(approval_id, payload, session, user)


@router.post("/{approval_id}/resubmit", response_model=ApprovalRead)
async def resubmit(
    approval_id: str,
    payload: ApprovalDecision,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> ApprovalRequest:
    """Re-open a changes-requested task after its creator has edited it."""
    approval = await session.get(ApprovalRequest, approval_id)
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found")
    if approval.status != ApprovalStatus.CHANGES_REQUESTED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Approval is not awaiting changes")
    task = await session.get(Task, approval.task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    await ensure_resource_access(session, user, task.target_accounts, task.created_by)
    roles = await user_role_names(session, user)
    if task.created_by != user.id and not roles.intersection({"admin", "ops_manager"}):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the task creator can resubmit it")
    approval.status = ApprovalStatus.PENDING
    approval.reviewer_id = None
    approval.review_note = payload.note
    transition_task(task, TaskStatus.PENDING_APPROVAL, reason="approval resubmission")
    if task.type == "content.review":
        content_id = str(task.params.get("content_id", ""))
        content = await session.get(ContentItem, content_id)
        if content is not None:
            content.status = ContentStatus.PENDING_REVIEW
    session.add(
        AuditLog(
            actor_id=user.id,
            action="approval.resubmitted",
            resource_type="task",
            resource_id=task.id,
            metadata_json={"note": payload.note},
        )
    )
    await session.commit()
    await session.refresh(approval)
    return approval
