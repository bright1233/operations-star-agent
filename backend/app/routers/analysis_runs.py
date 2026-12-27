import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from kombu.exceptions import OperationalError
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.permissions import ensure_account_access, require_roles
from app.core.statuses import AnalysisRunStatus
from app.deps import current_user, db_session
from app.models import (
    AnalysisItem,
    AnalysisRelation,
    AnalysisRun,
    AuditLog,
    CompetitorCollectionConfig,
    CompetitorTarget,
    ManagedRole,
    User,
    XAccount,
)
from app.schemas import (
    AnalysisCollectRequest,
    AnalysisExportRequest,
    AnalysisImportRequest,
    AnalysisImportResult,
    AnalysisItemRead,
    AnalysisQueueResponse,
    AnalysisRunCreate,
    AnalysisRunRead,
    AnalysisSummaryRead,
    CompetitorCollectionConfigUpdate,
    CompetitorTargetCreate,
    CompetitorTargetRead,
    CompetitorTargetUpdate,
)
from app.services.analysis import import_analysis_items
from app.tools.analysis_source import extract_analysis_items
from app.worker.tasks import collect_analysis_run, collect_competitor_timeline, import_analysis_run

router = APIRouter(prefix="/analysis-runs", tags=["analysis-runs"])
competitors_router = APIRouter(prefix="/competitors", tags=["competitors"])


@router.post("", response_model=AnalysisRunRead, status_code=status.HTTP_201_CREATED)
async def create_run(
    payload: AnalysisRunCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AnalysisRun:
    if payload.account_id:
        await ensure_account_access(session, user, [payload.account_id])
    run = AnalysisRun(**payload.model_dump(), requested_by=user.id)
    session.add(run)
    await session.flush()
    session.add(AuditLog(actor_id=user.id, action="analysis_run.created", resource_type="analysis_run", resource_id=run.id))
    await session.commit()
    await session.refresh(run)
    return run


@router.get("", response_model=list[AnalysisRunRead])
async def list_runs(
    kind: str | None = None,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> list[AnalysisRun]:
    query = select(AnalysisRun).order_by(AnalysisRun.created_at.desc()).limit(100)
    if kind:
        query = query.where(AnalysisRun.kind == kind)
    return list((await session.scalars(query)).all())


async def owned_run(run_id: str, session: AsyncSession, user: User) -> AnalysisRun:
    run = await session.scalar(select(AnalysisRun).where(AnalysisRun.id == run_id))
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Analysis run not found")
    return run


@router.get("/{run_id}", response_model=AnalysisRunRead)
async def get_run(
    run_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AnalysisRun:
    return await owned_run(run_id, session, user)


@router.post("/{run_id}/import", response_model=AnalysisImportResult)
async def import_run(
    run_id: str,
    payload: AnalysisImportRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AnalysisImportResult:
    run = await owned_run(run_id, session, user)
    if run.status in {AnalysisRunStatus.QUEUED, AnalysisRunStatus.IMPORTING}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Analysis run is already processing")
    counts = await import_analysis_items(session, run, payload.items, payload.raw_payload)
    session.add(AuditLog(actor_id=user.id, action="analysis_run.imported", resource_type="analysis_run", resource_id=run.id, metadata_json={"imported": counts.imported, "skipped": counts.skipped}))
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        run.status = AnalysisRunStatus.FAILED
        run.error_message = str(exc)[:900]
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Analysis import conflict") from exc
    return AnalysisImportResult(run_id=run.id, kind=run.kind, imported=counts.imported, skipped=counts.skipped, item_count=counts.item_count, status=run.status)


@router.post("/{run_id}/import-export", response_model=AnalysisImportResult)
async def import_export(
    run_id: str,
    payload: AnalysisExportRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AnalysisImportResult:
    run = await owned_run(run_id, session, user)
    return await _import_export_payload(run, payload.payload, session, user, "analysis_run.imported_export")


async def _import_export_payload(
    run: AnalysisRun,
    payload: dict[str, object],
    session: AsyncSession,
    user: User,
    action: str,
) -> AnalysisImportResult:
    if run.status in {AnalysisRunStatus.QUEUED, AnalysisRunStatus.IMPORTING}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Analysis run is already processing")
    items = extract_analysis_items(run.kind, payload)
    if not items:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="No compatible analysis items found")
    counts = await import_analysis_items(session, run, items, payload)
    session.add(
        AuditLog(
            actor_id=user.id,
            action=action,
            resource_type="analysis_run",
            resource_id=run.id,
            metadata_json={"imported": counts.imported, "skipped": counts.skipped, "source": "extension_export"},
        )
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Analysis import conflict") from exc
    return AnalysisImportResult(run_id=run.id, kind=run.kind, imported=counts.imported, skipped=counts.skipped, item_count=counts.item_count, status=run.status)


async def _read_export_file(file: UploadFile) -> dict[str, object]:
    content = await file.read(10 * 1024 * 1024 + 1)
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Export file is too large")
    try:
        payload = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Export file must be valid UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Export file must contain a JSON object")
    return payload


@router.post("/{run_id}/upload", response_model=AnalysisImportResult)
async def upload_export(
    run_id: str,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AnalysisImportResult:
    run = await owned_run(run_id, session, user)
    payload = await _read_export_file(file)
    return await _import_export_payload(run, payload, session, user, "analysis_run.uploaded_export")


async def _queue_analysis_run(
    run: AnalysisRun,
    user: User,
    session: AsyncSession,
    items: list[dict[str, object]],
    raw_payload: dict[str, object],
) -> AnalysisQueueResponse:
    if run.status in {AnalysisRunStatus.QUEUED, AnalysisRunStatus.IMPORTING}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Analysis run is already processing")
    try:
        Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2).ping()
    except (RedisError, OSError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Worker queue unavailable: {exc}") from exc
    run.status = AnalysisRunStatus.QUEUED
    run.error_message = None
    run.queued_at = datetime.now(UTC)
    run.dispatch_attempt = int(run.dispatch_attempt or 0) + 1
    run.dispatch_lease_expires_at = datetime.now(UTC) + timedelta(seconds=settings.analysis_dispatch_lease_seconds)
    run.celery_task_id = None
    run.queue_name = "default"
    await session.commit()
    try:
        queued = import_analysis_run.delay(run.id, user.id, items, raw_payload)
    except (OperationalError, RedisError, OSError) as exc:
        run.status = AnalysisRunStatus.CREATED
        run.error_message = str(exc)[:900]
        run.dispatch_lease_expires_at = None
        await session.commit()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Worker queue unavailable: {exc}") from exc
    run.celery_task_id = queued.id
    run.dispatch_lease_expires_at = None
    session.add(
        AuditLog(
            actor_id=user.id,
            action="analysis_run.queued",
            resource_type="analysis_run",
            resource_id=run.id,
            metadata_json={"queue_id": queued.id, "item_count": len(items)},
        )
    )
    await session.commit()
    return AnalysisQueueResponse(run_id=run.id, status=AnalysisRunStatus.QUEUED, queue_id=queued.id)


@router.post("/{run_id}/queue", response_model=AnalysisQueueResponse, status_code=status.HTTP_202_ACCEPTED)
async def queue_import(
    run_id: str,
    payload: AnalysisImportRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AnalysisQueueResponse:
    run = await owned_run(run_id, session, user)
    return await _queue_analysis_run(run, user, session, payload.items, payload.raw_payload)


@router.post("/{run_id}/queue-export", response_model=AnalysisQueueResponse, status_code=status.HTTP_202_ACCEPTED)
async def queue_export(
    run_id: str,
    payload: AnalysisExportRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AnalysisQueueResponse:
    run = await owned_run(run_id, session, user)
    items = extract_analysis_items(run.kind, payload.payload)
    if not items:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="No compatible analysis items found")
    return await _queue_analysis_run(run, user, session, items, payload.payload)


@router.post("/{run_id}/queue-upload", response_model=AnalysisQueueResponse, status_code=status.HTTP_202_ACCEPTED)
async def queue_upload(
    run_id: str,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AnalysisQueueResponse:
    run = await owned_run(run_id, session, user)
    payload = await _read_export_file(file)
    items = extract_analysis_items(run.kind, payload)
    if not items:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="No compatible analysis items found")
    return await _queue_analysis_run(run, user, session, items, payload)


@router.post("/{run_id}/collect", response_model=AnalysisQueueResponse, status_code=status.HTTP_202_ACCEPTED)
async def queue_browser_collection(
    run_id: str,
    payload: AnalysisCollectRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AnalysisQueueResponse:
    """Queue a bounded read-only Selenium/CDP scan for an account analysis run."""
    run = await owned_run(run_id, session, user)
    if run.kind != "reply":
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Browser collection currently supports reply runs")
    if run.status in {AnalysisRunStatus.QUEUED, AnalysisRunStatus.IMPORTING}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Analysis run is already processing")
    if not run.account_id:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The analysis run must have an account for browser collection")
    account_ids = payload.account_ids or [run.account_id]
    if set(account_ids) != {run.account_id}:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Collection account must match the analysis run account")
    await ensure_account_access(session, user, account_ids)
    accounts = list((await session.scalars(select(XAccount).where(XAccount.id.in_(account_ids)))).all())
    if len(accounts) != len(set(account_ids)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    try:
        Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2).ping()
        run.status = AnalysisRunStatus.QUEUED
        run.error_message = None
        run.queued_at = datetime.now(UTC)
        run.dispatch_attempt = int(run.dispatch_attempt or 0) + 1
        run.dispatch_lease_expires_at = datetime.now(UTC) + timedelta(seconds=settings.analysis_dispatch_lease_seconds)
        run.celery_task_id = None
        run.queue_name = "browser"
        await session.commit()
        queued = collect_analysis_run.delay(run.id, user.id, {**payload.model_dump(), "account_ids": account_ids})
    except (OperationalError, RedisError, OSError) as exc:
        run.status = AnalysisRunStatus.CREATED
        run.error_message = str(exc)[:900]
        run.dispatch_lease_expires_at = None
        await session.commit()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Worker queue unavailable: {exc}") from exc
    run.celery_task_id = queued.id
    run.dispatch_lease_expires_at = None
    session.add(
        AuditLog(
            actor_id=user.id,
            action="analysis_run.collection_queued",
            resource_type="analysis_run",
            resource_id=run.id,
            metadata_json={"queue_id": queued.id, "account_ids": account_ids},
        )
    )
    await session.commit()
    return AnalysisQueueResponse(run_id=run.id, status=AnalysisRunStatus.QUEUED, queue_id=queued.id)


@router.get("/{run_id}/items", response_model=list[AnalysisItemRead])
async def list_run_items(
    run_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> list[AnalysisItem]:
    await owned_run(run_id, session, user)
    return list((await session.scalars(select(AnalysisItem).where(AnalysisItem.run_id == run_id).order_by(AnalysisItem.engagement.desc()))).all())


@router.get("/{run_id}/summary", response_model=AnalysisSummaryRead)
async def summarize_run(
    run_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AnalysisSummaryRead:
    run = await owned_run(run_id, session, user)
    items = list((await session.scalars(select(AnalysisItem).where(AnalysisItem.run_id == run.id))).all())
    relation_count = int(
        (await session.scalar(select(func.count()).select_from(AnalysisRelation).where(AnalysisRelation.run_id == run.id)))
        or 0
    )
    totals = {
        "likes": sum(item.likes for item in items),
        "replies": sum(item.replies for item in items),
        "reposts": sum(item.reposts for item in items),
        "views": sum(item.views for item in items),
        "engagement": sum(item.engagement for item in items),
    }
    by_date: dict[str, int] = {}
    for item in items:
        if item.metric_date:
            by_date[item.metric_date] = by_date.get(item.metric_date, 0) + item.engagement
    return AnalysisSummaryRead(
        run_id=run.id,
        kind=run.kind,
        item_count=len(items),
        relation_count=relation_count,
        totals=totals,
        by_date=dict(sorted(by_date.items())),
        top_items=sorted(items, key=lambda item: item.engagement, reverse=True)[:10],
    )


@competitors_router.get("", response_model=list[CompetitorTargetRead])
async def list_competitors(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[CompetitorTarget]:
    return list((await session.scalars(select(CompetitorTarget).order_by(CompetitorTarget.handle))).all())


@competitors_router.get("/workspace")
async def competitor_workspace(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[dict[str, object]]:
    targets = list((await session.scalars(select(CompetitorTarget).order_by(CompetitorTarget.handle))).all())
    configs = list((await session.scalars(select(CompetitorCollectionConfig))).all())
    config_by_target = {item.competitor_id: item for item in configs}
    runs = list(
        (
            await session.scalars(
                select(AnalysisRun)
                .where(AnalysisRun.kind == "competitor")
                .order_by(AnalysisRun.created_at.desc())
                .limit(300)
            )
        ).all()
    )
    latest_by_handle: dict[str, AnalysisRun] = {}
    for run in runs:
        if run.competitor_handle:
            latest_by_handle.setdefault(run.competitor_handle.lower(), run)
    return [
        {
            "id": target.id,
            "handle": target.handle,
            "display_name": target.display_name,
            "notes": target.notes,
            "enabled": target.enabled,
            "config": (
                {
                    "account_id": config.account_id,
                    "enabled": config.enabled,
                    "window_start": config.window_start,
                    "window_end": config.window_end,
                    "max_scrolls": config.max_scrolls,
                    "max_records": config.max_records,
                    "max_attempts": config.max_attempts,
                    "retry_delay_seconds": config.retry_delay_seconds,
                    "version": config.version,
                }
                if (config := config_by_target.get(target.id))
                else None
            ),
            "latest_run": (
                {
                    "id": run.id,
                    "status": run.status,
                    "item_count": run.item_count,
                    "error_message": run.error_message,
                    "created_at": run.created_at,
                    "finished_at": run.finished_at,
                }
                if (run := latest_by_handle.get(target.handle.lower()))
                else None
            ),
        }
        for target in targets
    ]


@competitors_router.post("", response_model=CompetitorTargetRead, status_code=status.HTTP_201_CREATED)
async def create_competitor(
    payload: CompetitorTargetCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "operator")),
) -> CompetitorTarget:
    handle = payload.handle.lstrip("@").lower()
    if await session.scalar(select(CompetitorTarget).where(CompetitorTarget.handle == handle)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Competitor already exists")
    target = CompetitorTarget(handle=handle, display_name=payload.display_name, notes=payload.notes, created_by=user.id)
    session.add(target)
    await session.commit()
    await session.refresh(target)
    return target


@competitors_router.patch("/{target_id}", response_model=CompetitorTargetRead)
async def update_competitor(
    target_id: str,
    payload: CompetitorTargetUpdate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "operator")),
) -> CompetitorTarget:
    target = await session.get(CompetitorTarget, target_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Competitor not found")
    for key, value in payload.model_dump(exclude_none=True).items():
        setattr(target, key, value)
    await session.commit()
    await session.refresh(target)
    return target


@competitors_router.delete("/{target_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_competitor(
    target_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> None:
    target = await session.get(CompetitorTarget, target_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Competitor not found")
    await session.delete(target)
    await session.commit()


@competitors_router.put("/{target_id}/config")
async def update_competitor_config(
    target_id: str,
    payload: CompetitorCollectionConfigUpdate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "operator")),
) -> dict[str, object]:
    target = await session.get(CompetitorTarget, target_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Competitor not found")
    await ensure_account_access(session, user, [payload.account_id])
    role = await session.scalar(select(ManagedRole).where(ManagedRole.account_id == payload.account_id))
    if role is None or role.sync_status != "ready":
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Select a synchronized role with an active browser profile")
    config = await session.scalar(
        select(CompetitorCollectionConfig).where(CompetitorCollectionConfig.competitor_id == target.id)
    )
    if config is None:
        config = CompetitorCollectionConfig(
            competitor_id=target.id,
            account_id=payload.account_id,
            updated_by=user.id,
        )
        session.add(config)
    for key, value in payload.model_dump().items():
        setattr(config, key, value)
    config.updated_by = user.id
    config.version = int(config.version or 0) + 1
    stale_runs = list(
        (
            await session.scalars(
                select(AnalysisRun).where(
                    AnalysisRun.kind == "competitor",
                    AnalysisRun.competitor_handle == target.handle,
                    AnalysisRun.status.in_([AnalysisRunStatus.QUEUED, AnalysisRunStatus.IMPORTING]),
                )
            )
        ).all()
    )
    for run in stale_runs:
        run.status = AnalysisRunStatus.FAILED
        run.error_message = "Competitor collection configuration was updated before this run completed"
        run.finished_at = datetime.now(UTC)
    await session.commit()
    return {"target_id": target.id, "version": config.version, "enabled": config.enabled}


async def _queue_competitor_run(
    target: CompetitorTarget,
    config: CompetitorCollectionConfig,
    session: AsyncSession,
    user: User,
) -> AnalysisQueueResponse:
    try:
        Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2).ping()
    except (RedisError, OSError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Worker queue unavailable: {exc}") from exc
    run = AnalysisRun(
        kind="competitor",
        source="web_competitor_timeline",
        status=AnalysisRunStatus.QUEUED,
        requested_by=user.id,
        account_id=config.account_id,
        competitor_handle=target.handle,
        raw_payload={"competitor_id": target.id, "config_version": config.version, "attempt": 1},
        queued_at=datetime.now(UTC),
        dispatch_attempt=1,
        dispatch_lease_expires_at=datetime.now(UTC) + timedelta(seconds=settings.analysis_dispatch_lease_seconds),
        queue_name="browser",
    )
    session.add(run)
    await session.commit()
    try:
        queued = collect_competitor_timeline.delay(run.id)
        run.celery_task_id = queued.id
        run.dispatch_lease_expires_at = None
        run.raw_payload = {**(run.raw_payload or {}), "celery_task_id": queued.id}
        await session.commit()
    except (OperationalError, RedisError, OSError) as exc:
        run.status = AnalysisRunStatus.FAILED
        run.error_message = str(exc)[:900]
        run.finished_at = datetime.now(UTC)
        await session.commit()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f"Worker queue unavailable: {exc}") from exc
    return AnalysisQueueResponse(run_id=run.id, status=run.status, queue_id=queued.id)


@competitors_router.post("/{target_id}/run", response_model=AnalysisQueueResponse, status_code=status.HTTP_202_ACCEPTED)
async def run_competitor_collection(
    target_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "operator")),
) -> AnalysisQueueResponse:
    target = await session.get(CompetitorTarget, target_id)
    config = await session.scalar(
        select(CompetitorCollectionConfig).where(CompetitorCollectionConfig.competitor_id == target_id)
    )
    if target is None or config is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Configure the competitor before running collection")
    if not target.enabled:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Competitor is disabled")
    await ensure_account_access(session, user, [config.account_id])
    active = await session.scalar(
        select(AnalysisRun).where(
            AnalysisRun.kind == "competitor",
            AnalysisRun.competitor_handle == target.handle,
            AnalysisRun.status.in_([AnalysisRunStatus.QUEUED, AnalysisRunStatus.IMPORTING]),
        )
    )
    if active is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This competitor already has a collection in progress")
    return await _queue_competitor_run(target, config, session, user)


@competitors_router.get("/{target_id}/performance")
async def competitor_performance(
    target_id: str,
    days: int = 7,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> dict[str, object]:
    target = await session.get(CompetitorTarget, target_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Competitor not found")
    days = 7
    since = datetime.now(UTC) - timedelta(days=days)
    runs = list(
        (
            await session.scalars(
                select(AnalysisRun)
                .where(
                    AnalysisRun.kind == "competitor",
                    AnalysisRun.competitor_handle == target.handle,
                    AnalysisRun.created_at >= since,
                )
                .order_by(AnalysisRun.created_at)
            )
        ).all()
    )
    run_ids = [run.id for run in runs]
    items = list(
        (
            await session.scalars(select(AnalysisItem).where(AnalysisItem.run_id.in_(run_ids)))
        ).all()
    ) if run_ids else []
    items_by_run: dict[str, list[AnalysisItem]] = {}
    for item in items:
        items_by_run.setdefault(item.run_id, []).append(item)
    completed_runs = [run for run in runs if run.status == AnalysisRunStatus.COMPLETED]
    latest = completed_runs[-1] if completed_runs else None
    latest_items = items_by_run.get(latest.id, []) if latest else []
    local_today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    trend_dates = [local_today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    trend_by_date = {
        trend_date.isoformat(): {
            "date": trend_date.isoformat(),
            "run_id": latest.id if latest else "",
            "status": AnalysisRunStatus.COMPLETED if latest else "not_collected",
            "posts": 0,
            "likes": 0,
            "replies": 0,
            "reposts": 0,
            "views": 0,
            "engagement": 0,
        }
        for trend_date in trend_dates
    }
    for item in latest_items:
        try:
            published_at = datetime.fromisoformat(item.published_at)
            if published_at.tzinfo is None:
                published_at = published_at.replace(tzinfo=UTC)
            item_date = published_at.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        except ValueError:
            item_date = item.metric_date
        day = trend_by_date.get(item_date)
        if day is None:
            continue
        day["posts"] += 1
        day["likes"] += item.likes
        day["replies"] += item.replies
        day["reposts"] += item.reposts
        day["views"] += item.views
        day["engagement"] += item.engagement
    daily = list(trend_by_date.values())
    top_items = sorted(latest_items, key=lambda item: item.engagement, reverse=True)[:10]
    return {
        "target": {"id": target.id, "handle": target.handle, "display_name": target.display_name},
        "summary": {
            "posts": len(latest_items),
            "likes": sum(item.likes for item in latest_items),
            "replies": sum(item.replies for item in latest_items),
            "reposts": sum(item.reposts for item in latest_items),
            "views": sum(item.views for item in latest_items),
            "engagement": sum(item.engagement for item in latest_items),
        },
        "daily": daily,
        "top_items": [
            {
                "id": item.id,
                "text": item.text,
                "author_handle": item.author_handle,
                "published_at": item.published_at,
                "likes": item.likes,
                "replies": item.replies,
                "reposts": item.reposts,
                "views": item.views,
                "engagement": item.engagement,
                "url": (item.metadata_json or {}).get("url", ""),
            }
            for item in top_items
        ],
        "runs": [
            {
                "id": run.id,
                "status": run.status,
                "item_count": run.item_count,
                "error_message": run.error_message,
                "created_at": run.created_at,
                "finished_at": run.finished_at,
            }
            for run in reversed(runs[-20:])
        ],
    }
