import asyncio
import csv
from datetime import date, timedelta
from io import StringIO

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.permissions import accessible_account_ids, ensure_account_access, require_admin
from app.core.statuses import (
    AccountStatus,
    AnalysisRunStatus,
    ApprovalStatus,
    ContentStatus,
    TaskStatus,
)
from app.deps import current_user, db_session
from app.models import (
    AnalysisItem,
    AnalysisRun,
    AnalyticsCollectionConfig,
    ApprovalRequest,
    BrowserProfile,
    ContentItem,
    ManagedRole,
    MetricsDaily,
    Task,
    TaskTemplate,
    User,
    XAccount,
)
from app.schemas import (
    AnalyticsCollectionConfigRead,
    AnalyticsCollectionConfigUpdate,
    AnalyticsCollectionJobRead,
    AnalyticsOverview,
    MetricsRead,
    MetricsReport,
    MetricsUpsert,
    StructuredAnalysisRequest,
    ToolExecutionRead,
)
from app.services.controls import get_emergency_stop
from app.services.model_health import model_health
from app.services.operation_metrics import build_operation_metrics
from app.services.worker_supervisor import worker_online
from app.tools.adapters import execute_registered_tool
from app.tools.base import ToolContext

router = APIRouter(prefix="/analytics", tags=["analytics"])


async def count(session: AsyncSession, query) -> int:
    return int((await session.scalar(query)) or 0)


async def _collection_jobs(session: AsyncSession, config: AnalyticsCollectionConfig) -> list[AnalyticsCollectionJobRead]:
    roles = list((await session.scalars(select(ManagedRole).where(ManagedRole.account_id.is_not(None)).order_by(ManagedRole.name))).all())
    account_ids = [role.account_id for role in roles if role.account_id]
    runs = list((await session.scalars(select(AnalysisRun).where(AnalysisRun.source == "web_scheduled_timeline", AnalysisRun.account_id.in_(account_ids)).order_by(AnalysisRun.created_at.desc()))).all()) if account_ids else []
    latest: dict[tuple[str, str], AnalysisRun] = {}
    for run in runs:
        if run.account_id:
            latest.setdefault((run.account_id, run.kind), run)
    return [
        AnalyticsCollectionJobRead(
            account_id=role.account_id or "",
            role_name=role.name,
            kind=kind,
            enabled=config.enabled,
            window=f"{config.window_start} - {config.window_end}",
            max_scrolls=config.max_scrolls,
            max_records=config.max_records,
            last_status=latest[(role.account_id or "", kind)].status if (role.account_id or "", kind) in latest else "not_collected",
            last_count=int(latest[(role.account_id or "", kind)].item_count or 0) if (role.account_id or "", kind) in latest else 0,
            last_finished_at=latest[(role.account_id or "", kind)].finished_at if (role.account_id or "", kind) in latest else None,
            last_error=latest[(role.account_id or "", kind)].error_message or "" if (role.account_id or "", kind) in latest else "",
        )
        for role in roles
        for kind in ("main_post", "reply")
    ]


async def _collection_config_read(session: AsyncSession) -> AnalyticsCollectionConfigRead:
    config = await session.get(AnalyticsCollectionConfig, "default")
    if config is None:
        config = AnalyticsCollectionConfig(id="default")
        session.add(config)
        await session.commit()
        await session.refresh(config)
    return AnalyticsCollectionConfigRead(
        enabled=config.enabled,
        window_start=config.window_start,
        window_end=config.window_end,
        max_scrolls=config.max_scrolls,
        max_records=config.max_records,
        max_attempts=config.max_attempts,
        retry_delay_seconds=config.retry_delay_seconds,
        version=config.version,
        updated_at=config.updated_at,
        jobs=await _collection_jobs(session, config),
    )


@router.get("/collection-config", response_model=AnalyticsCollectionConfigRead)
async def get_collection_config(session: AsyncSession = Depends(db_session), _: User = Depends(current_user)) -> AnalyticsCollectionConfigRead:
    return await _collection_config_read(session)


@router.put("/collection-config", response_model=AnalyticsCollectionConfigRead)
async def update_collection_config(payload: AnalyticsCollectionConfigUpdate, session: AsyncSession = Depends(db_session), user: User = Depends(require_admin())) -> AnalyticsCollectionConfigRead:
    config = await session.get(AnalyticsCollectionConfig, "default")
    if config is None:
        config = AnalyticsCollectionConfig(id="default")
        session.add(config)
    for key, value in payload.model_dump().items():
        setattr(config, key, value)
    stale_runs = list((await session.scalars(select(AnalysisRun).where(AnalysisRun.source == "web_scheduled_timeline", AnalysisRun.status.in_([AnalysisRunStatus.QUEUED, AnalysisRunStatus.IMPORTING])))).all())
    for run in stale_runs:
        run.status = AnalysisRunStatus.FAILED
        run.error_message = "Collection configuration was updated before this run completed"
    config.version += 1
    config.updated_by = user.id
    await session.commit()
    await session.refresh(config)
    return await _collection_config_read(session)


@router.get("/overview", response_model=AnalyticsOverview)
async def overview(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> AnalyticsOverview:
    visible_account_ids = await accessible_account_ids(session, user)
    managed_roles = list((await session.scalars(select(ManagedRole).where(ManagedRole.account_id.is_not(None)))).all())
    managed_account_ids = {
        role.account_id for role in managed_roles if role.account_id and role.account_id in visible_account_ids
    }
    managed_role_ids = {
        role.id for role in managed_roles if role.account_id and role.account_id in visible_account_ids
    }
    active_managed_account_ids = {
        account_id
        for account_id in (
            await session.scalars(
                select(XAccount.id).where(
                    XAccount.id.in_(managed_account_ids),
                    XAccount.status == AccountStatus.ACTIVE,
                )
            )
        ).all()
    } if managed_account_ids else set()
    active_profile_account_ids = {
        account_id
        for account_id in (
            await session.scalars(
                select(BrowserProfile.account_id).where(
                    BrowserProfile.account_id.in_(managed_account_ids),
                    BrowserProfile.status == "active",
                )
            )
        ).all()
        if account_id
    } if managed_account_ids else set()
    operational_roles = sum(
        1
        for role in managed_roles
        if role.account_id in managed_account_ids
        and role.sync_status == "ready"
        and role.account_id in active_managed_account_ids
        and role.account_id in active_profile_account_ids
    )
    account_filter = XAccount.id.in_(visible_account_ids) if visible_account_ids else XAccount.id == "__no_visible_accounts__"
    profile_filter = BrowserProfile.account_id.in_(visible_account_ids) if visible_account_ids else BrowserProfile.account_id == "__no_visible_accounts__"
    task_filter = Task.params["role_id"].as_string().in_(managed_role_ids) if managed_role_ids else Task.id == "__no_managed_tasks__"
    task_filter = task_filter & Task.params["exclude_from_operations_stats"].as_boolean().is_not(True)
    scheduled_templates = list((await session.scalars(select(TaskTemplate))).all())
    visible_templates = [
        template
        for template in scheduled_templates
        if not template.target_accounts or set(template.target_accounts).intersection(visible_account_ids)
    ]
    pending_template_count = sum(
        1
        for template in visible_templates
        if template.enabled
    )
    paused_template_count = sum(1 for template in visible_templates if not template.enabled)
    analysis_filter = AnalysisRun.account_id.in_(managed_account_ids) if managed_account_ids else AnalysisRun.id == "__no_managed_analysis__"
    redis_status = "异常"
    try:
        await asyncio.to_thread(Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1).ping)
        redis_status = "正常"
    except (RedisError, OSError, ValueError):
        pass
    model_status = model_health(probe=False)
    emergency_stop, _ = await asyncio.to_thread(get_emergency_stop)
    worker_status = "正常" if await asyncio.to_thread(worker_online) else "未运行"
    return AnalyticsOverview(
        active_accounts=await count(session, select(func.count()).select_from(XAccount).where(account_filter, XAccount.status == AccountStatus.ACTIVE)),
        total_accounts=await count(session, select(func.count()).select_from(XAccount).where(account_filter)),
        managed_roles_total=len(managed_roles),
        operational_roles=operational_roles,
        users_total=await count(session, select(func.count()).select_from(User)),
        pending_tasks=pending_template_count,
        task_templates_total=len(visible_templates),
        paused_task_templates=paused_template_count,
        pending_approvals=await count(session, select(func.count()).select_from(ApprovalRequest).join(Task, Task.id == ApprovalRequest.task_id).where(ApprovalRequest.status == ApprovalStatus.PENDING)),
        content_drafts=await count(session, select(func.count()).select_from(ContentItem).where(ContentItem.status == ContentStatus.DRAFT)),
        content_pending_review=await count(session, select(func.count()).select_from(ContentItem).where(ContentItem.status == ContentStatus.PENDING_REVIEW)),
        tasks_success=await count(session, select(func.count()).select_from(Task).where(task_filter, Task.status == TaskStatus.SUCCESS)),
        tasks_failed=await count(session, select(func.count()).select_from(Task).where(task_filter, Task.status == TaskStatus.FAILED)),
        browser_profiles_total=await count(session, select(func.count()).select_from(BrowserProfile).where(profile_filter)),
        browser_profiles_active=await count(session, select(func.count()).select_from(BrowserProfile).where(profile_filter, BrowserProfile.status == "active")),
        analysis_runs=await count(session, select(func.count()).select_from(AnalysisRun).where(analysis_filter)),
        analysis_runs_completed=await count(
            session,
            select(func.count()).select_from(AnalysisRun).where(analysis_filter, AnalysisRun.status == AnalysisRunStatus.COMPLETED),
        ),
        analysis_runs_failed=await count(
            session,
            select(func.count()).select_from(AnalysisRun).where(analysis_filter, AnalysisRun.status == AnalysisRunStatus.FAILED),
        ),
        analysis_items=await count(session, select(func.count()).select_from(AnalysisItem).join(AnalysisRun, AnalysisRun.id == AnalysisItem.run_id).where(analysis_filter)),
        services={"api": "正常", "redis": redis_status, "model": "正常" if model_status["llm"].get("configured") else "未配置", "worker": worker_status},
        risk_controls={"dry_run": settings.global_dry_run, "write_enabled": settings.global_write_enabled, "emergency_stop": emergency_stop},
    )


@router.post("/metrics", response_model=MetricsRead, status_code=status.HTTP_201_CREATED)
async def upsert_metrics(
    payload: MetricsUpsert,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> MetricsDaily:
    await ensure_account_access(session, user, [payload.account_id])
    account = await session.get(XAccount, payload.account_id)
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    metric = await session.scalar(
        select(MetricsDaily).where(MetricsDaily.account_id == payload.account_id, MetricsDaily.metric_date == payload.metric_date)
    )
    if metric is None:
        metric = MetricsDaily(**payload.model_dump())
        session.add(metric)
    else:
        for key, value in payload.model_dump().items():
            setattr(metric, key, value)
    try:
        await session.commit()
        await session.refresh(metric)
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Metric update conflict") from exc
    return metric


@router.get("/reports/overview", response_model=MetricsReport)
async def metrics_report(
    account_id: str,
    start_date: str,
    end_date: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> MetricsReport:
    await ensure_account_access(session, user, [account_id])
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Dates must use YYYY-MM-DD") from exc
    if end < start or (end - start).days > 366:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid report date range")
    result = await session.scalars(
        select(MetricsDaily).where(
            MetricsDaily.account_id == account_id,
            MetricsDaily.metric_date >= start_date,
            MetricsDaily.metric_date <= end_date,
        ).order_by(MetricsDaily.metric_date)
    )
    rows = list(result.all())
    labels: list[str] = []
    cursor = start
    while cursor <= end:
        labels.append(cursor.isoformat())
        cursor += timedelta(days=1)
    keys = ("impressions", "likes", "replies", "reposts", "views", "posts")
    by_day = {row.metric_date: row for row in rows}
    series = {key: [int(getattr(by_day.get(label), key, 0) or 0) for label in labels] for key in keys}
    return MetricsReport(start_date=start_date, end_date=end_date, labels=labels, series=series, totals={key: sum(values) for key, values in series.items()})


@router.get("/reports/overview.csv")
async def metrics_report_csv(
    account_id: str,
    start_date: str,
    end_date: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> StreamingResponse:
    report = await metrics_report(account_id, start_date, end_date, session, user)
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(["date", "impressions", "likes", "replies", "reposts", "views", "posts"])
    for index, label in enumerate(report.labels):
        writer.writerow([label] + [report.series[key][index] for key in ("impressions", "likes", "replies", "reposts", "views", "posts")])
    return StreamingResponse(
        iter([output.getvalue().encode("utf-8-sig")]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="metrics-{account_id}-{start_date}-{end_date}.csv"'},
    )


@router.get("/role-performance")
async def role_performance(
    account_id: str,
    start_date: str,
    end_date: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> dict[str, object]:
    """Return canonical operational metrics for one role/account."""
    await ensure_account_access(session, user, [account_id])
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Dates must use YYYY-MM-DD") from exc
    if end < start or (end - start).days > 366:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid report date range")
    payload = await build_operation_metrics(session, {account_id}, start_date, end_date)
    return {
        "days": payload["days"],
        "summary": payload["summary"],
        "quality": payload["quality"],
        "scope": payload["scope"],
    }


async def run_structured_analysis(
    tool_name: str,
    payload: StructuredAnalysisRequest,
    user: User,
) -> ToolExecutionRead:
    result = execute_registered_tool(
        tool_name,
        {"items": payload.items, "events": payload.items},
        ToolContext(request_id=f"analysis-{tool_name}", user_id=user.id),
    )
    return ToolExecutionRead(
        success=result.success,
        data=result.data,
        error_code=result.error_code,
        message=result.message,
        metrics=result.metrics,
    )


@router.post("/competitors/analyze", response_model=ToolExecutionRead)
async def analyze_competitors(
    payload: StructuredAnalysisRequest, user: User = Depends(current_user)
) -> ToolExecutionRead:
    return await run_structured_analysis("x.competitor.analyze", payload, user)


@router.post("/engagement/analyze", response_model=ToolExecutionRead)
async def analyze_engagement(
    payload: StructuredAnalysisRequest, user: User = Depends(current_user)
) -> ToolExecutionRead:
    return await run_structured_analysis("x.engagement.analyze", payload, user)
