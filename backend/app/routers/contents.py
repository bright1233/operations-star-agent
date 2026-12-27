from datetime import UTC

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.model import ModelClientError, get_structured_model_client
from app.core.config import settings
from app.core.permissions import (
    accessible_account_ids,
    effective_permission_codes,
    ensure_account_access,
    ensure_resource_access,
    has_full_account_scope,
)
from app.core.statuses import TASK_TERMINAL_STATUSES, ContentStatus, TaskStatus
from app.deps import current_user, db_session
from app.models import ApprovalRequest, AuditLog, ContentItem, ContentVersion, Task, User, XAccount
from app.schemas import (
    ContentCreate,
    ContentGenerateRequest,
    ContentGenerateResponse,
    ContentPreviewRead,
    ContentRead,
    ContentScheduleRequest,
    ContentUpdate,
    ContentVersionRead,
    TaskRead,
)
from app.services.approval_policy import task_requires_approval
from app.services.media import MediaValidationError, preview_media_refs, validate_media_refs

router = APIRouter(prefix="/contents", tags=["contents"])


async def latest_content_version(session: AsyncSession, content_id: str) -> ContentVersion | None:
    return await session.scalar(
        select(ContentVersion)
        .where(ContentVersion.content_id == content_id)
        .order_by(ContentVersion.version.desc())
    )


async def save_content_version(
    session: AsyncSession,
    content: ContentItem,
    user: User,
    *,
    source: str | None = None,
) -> ContentVersion:
    latest = await latest_content_version(session, content.id)
    version = ContentVersion(
        content_id=content.id,
        version=(latest.version + 1 if latest else 1),
        body=content.body,
        media_refs=list(content.media_refs or []),
        created_by=user.id,
        source=source or content.source,
    )
    session.add(version)
    await session.flush()
    return version


@router.get("", response_model=list[ContentRead])
async def list_contents(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[ContentItem]:
    result = await session.scalars(
        select(ContentItem).order_by(ContentItem.updated_at.desc()).limit(200)
    )
    allowed_accounts = await accessible_account_ids(session, user)
    full_scope = await has_full_account_scope(session, user)
    return [
        content
        for content in result.all()
        if (
            content.account_id in allowed_accounts
            if content.account_id
            else content.created_by == user.id or full_scope
        )
    ]


@router.post("", response_model=ContentRead, status_code=status.HTTP_201_CREATED)
async def create_content(
    payload: ContentCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> ContentItem:
    if payload.account_id:
        await ensure_account_access(session, user, [payload.account_id])
    try:
        media_refs = validate_media_refs(payload.media_refs)
    except MediaValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    content = ContentItem(
        account_id=payload.account_id,
        created_by=user.id,
        body=payload.body,
        media_refs=media_refs,
        source=payload.source,
        scheduled_at=payload.scheduled_at,
    )
    session.add(content)
    await session.flush()
    await save_content_version(session, content, user)
    session.add(AuditLog(actor_id=user.id, action="content.created", resource_type="content", resource_id=content.id))
    await session.commit()
    await session.refresh(content)
    return content


async def owned_content(content_id: str, session: AsyncSession, user: User) -> ContentItem:
    content = await session.scalar(select(ContentItem).where(ContentItem.id == content_id))
    if content is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content not found")
    await ensure_resource_access(session, user, [content.account_id] if content.account_id else [], content.created_by)
    return content


@router.patch("/{content_id}", response_model=ContentRead)
async def update_content(
    content_id: str,
    payload: ContentUpdate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> ContentItem:
    content = await owned_content(content_id, session, user)
    updates = payload.model_dump(exclude_unset=True)
    if content.status in {ContentStatus.SCHEDULED, ContentStatus.PUBLISHED} and any(
        key in updates for key in ("body", "media_refs", "scheduled_at")
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Scheduled or published content is immutable; create a new version instead",
        )
    requested_status = updates.get("status")
    if requested_status in {
        ContentStatus.PENDING_REVIEW,
        ContentStatus.APPROVED,
        ContentStatus.SCHEDULED,
        ContentStatus.PUBLISHED,
        ContentStatus.FAILED,
    }:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Use the workflow endpoint to change content status",
        )
    if "media_refs" in updates and updates["media_refs"] is not None:
        try:
            updates["media_refs"] = validate_media_refs(updates["media_refs"])
        except MediaValidationError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    before_body = content.body
    before_media = list(content.media_refs or [])
    for key, value in updates.items():
        setattr(content, key, value)
    if content.body != before_body or list(content.media_refs or []) != before_media:
        await save_content_version(session, content, user)
    session.add(AuditLog(actor_id=user.id, action="content.updated", resource_type="content", resource_id=content.id))
    await session.commit()
    await session.refresh(content)
    return content


@router.post("/{content_id}/submit-review", response_model=ContentRead)
async def submit_review(
    content_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> ContentItem:
    content = await owned_content(content_id, session, user)
    if content.status != ContentStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only draft content can be submitted for review",
        )
    content.status = ContentStatus.PENDING_REVIEW
    review_task = Task(
        type="content.review",
        status=TaskStatus.PENDING_APPROVAL,
        created_by=user.id,
        params={"content_id": content.id},
        dry_run=True,
    )
    session.add(review_task)
    await session.flush()
    session.add(ApprovalRequest(task_id=review_task.id))
    session.add(AuditLog(actor_id=user.id, action="content.submitted_for_review", resource_type="content", resource_id=content.id))
    await session.commit()
    await session.refresh(content)
    return content


@router.get("/{content_id}/versions", response_model=list[ContentVersionRead])
async def list_content_versions(
    content_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> list[ContentVersion]:
    content = await owned_content(content_id, session, user)
    result = await session.scalars(
        select(ContentVersion)
        .where(ContentVersion.content_id == content.id)
        .order_by(ContentVersion.version.desc())
    )
    return list(result.all())


@router.get("/{content_id}/preview", response_model=ContentPreviewRead)
async def preview_content(
    content_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> dict:
    content = await owned_content(content_id, session, user)
    try:
        media = preview_media_refs(list(content.media_refs or []))
    except MediaValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return {"content_id": content.id, "body": content.body, "media": media}


@router.post("/{content_id}/schedule", response_model=TaskRead, status_code=status.HTTP_201_CREATED)
async def schedule_content(
    content_id: str,
    payload: ContentScheduleRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> Task:
    content = await owned_content(content_id, session, user)
    if content.status != ContentStatus.APPROVED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only approved content can be scheduled")
    if not content.account_id:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="A target account is required")
    await ensure_account_access(session, user, [content.account_id])
    account = await session.get(XAccount, content.account_id)
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    if account.status != "active":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Target account is not active")
    existing_tasks = await session.scalars(
        select(Task).where(Task.type == "x.post.publish")
    )
    if any(
        str((task.params or {}).get("content_id", "")) == content.id
        and task.status not in TASK_TERMINAL_STATUSES
        for task in existing_tasks.all()
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Content already has an active publish task")
    version = await latest_content_version(session, content.id)
    if version is None:
        version = await save_content_version(session, content, user)
    scheduled_at = payload.scheduled_at or content.scheduled_at
    if scheduled_at is not None and scheduled_at.tzinfo is None:
        scheduled_at = scheduled_at.replace(tzinfo=UTC)
    params = {
        "content_id": content.id,
        "content_version_id": version.id,
        "body": version.body,
        "text": version.body,
        "media_refs": list(version.media_refs or []),
        "account_id": account.id,
        "role_id": str((account.metadata_json or {}).get("role_id", "")),
    }
    task = Task(
        type="x.post.publish",
        status=(
            TaskStatus.PENDING_APPROVAL
            if task_requires_approval("x.post.publish", dry_run=bool(settings.global_dry_run))
            else TaskStatus.PENDING
        ),
        created_by=user.id,
        target_accounts=[account.id],
        params=params,
        dry_run=bool(settings.global_dry_run),
        idempotency_key=payload.idempotency_key or f"content-publish:{content.id}:{version.version}",
        scheduled_at=scheduled_at,
        permission_snapshot={"codes": list(await effective_permission_codes(session, user.id))},
        permission_version=1,
    )
    content.scheduled_at = scheduled_at
    content.status = ContentStatus.SCHEDULED
    session.add(task)
    await session.flush()
    if task.status == TaskStatus.PENDING_APPROVAL:
        session.add(ApprovalRequest(task_id=task.id))
    session.add(
        AuditLog(
            actor_id=user.id,
            action="content.scheduled",
            resource_type="content",
            resource_id=content.id,
            metadata_json={
                "task_id": task.id,
                "content_version_id": version.id,
                "scheduled_at": scheduled_at.isoformat() if scheduled_at else None,
                "live": True,
            },
        )
    )
    try:
        await session.commit()
        await session.refresh(task)
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Duplicate idempotency key") from exc
    return task


@router.post("/{content_id}/generate", response_model=ContentGenerateResponse)
async def generate_content(
    content_id: str,
    payload: ContentGenerateRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> ContentGenerateResponse:
    content = await owned_content(content_id, session, user)
    brief = payload.brief or content.body
    client = get_structured_model_client()
    if not client.enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "MODEL_UNAVAILABLE", "message": "Configure an LLM provider before generating content"},
        )
    try:
        result = await client.async_generate_candidates(
            brief=brief,
            persona=payload.persona,
            language=payload.language,
            count=payload.count,
            max_length=payload.max_length,
        )
    except ModelClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "MODEL_OUTPUT_INVALID", "message": str(exc)},
        ) from exc
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "MODEL_UNAVAILABLE", "message": "Model is not configured"},
        )
    session.add(
        AuditLog(
            actor_id=user.id,
            action="content.candidates_generated",
            resource_type="content",
            resource_id=content.id,
            metadata_json={"count": len(result.candidates), "model": client.model},
        )
    )
    await session.commit()
    return ContentGenerateResponse(
        content_id=content.id,
        candidates=result.candidates,
        notes=result.notes,
        model=client.model,
    )
