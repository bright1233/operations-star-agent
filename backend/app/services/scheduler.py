"""API-lifecycle scheduler that dispatches due Live tasks to the existing worker."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from kombu.exceptions import OperationalError
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import and_, or_, select, update

from app.core.config import settings
from app.core.metrics import TASK_QUEUE_DEPTH, TASK_STALE_RECOVERIES
from app.core.statuses import TASK_DISPATCHABLE_STATUSES, AnalysisRunStatus, TaskStatus
from app.db import SessionLocal
from app.models import (
    AnalysisRun,
    AnalyticsCollectionConfig,
    CompetitorCollectionConfig,
    CompetitorTarget,
    ManagedRole,
    Task,
    TaskExecutionEvent,
)
from app.services.agent_memory import cleanup_expired_memories
from app.services.approval_policy import task_has_approved_review
from app.services.locks import (
    AccountLockError,
    release_distributed_lock,
    try_acquire_distributed_lock,
)
from app.services.task_lifecycle import transition_task
from app.tools.registry import TOOL_REGISTRY
from app.worker.tasks import collect_competitor_timeline, collect_scheduled_timeline, execute_tool

logger = logging.getLogger(__name__)
_LOCAL_SCHEDULER_LOCK = asyncio.Lock()


def _utc_datetime(value: datetime | None) -> datetime | None:
    """Normalize SQLite/PostgreSQL datetime values before scheduler comparisons."""

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class SchedulerCoordinator:
    def __init__(self) -> None:
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._last_memory_maintenance_at: datetime | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="live-task-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.dispatch_due()
            except Exception:  # Scheduler failures must not terminate the API process.
                logger.exception("Live scheduler pass failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=settings.scheduler_interval_seconds)
            except TimeoutError:
                continue

    async def dispatch_due(self) -> None:
        """Run one scheduler pass under a distributed leader lease."""
        local_lock = False
        try:
            leader = try_acquire_distributed_lock(
                "scheduler_leader", ttl_seconds=settings.scheduler_leader_lock_seconds
            )
        except AccountLockError:
            if settings.app_env.lower() == "production":
                logger.warning("Scheduler skipped because Redis leader lock is unavailable")
                return
            # Local development often runs without Redis.  Keep a process-local
            # guard there while production remains fail-closed.
            if _LOCAL_SCHEDULER_LOCK.locked():
                return
            await _LOCAL_SCHEDULER_LOCK.acquire()
            local_lock = True
            leader = None
        if leader is None and not local_lock:
            return
        try:
            await self._dispatch_due_unlocked()
        finally:
            if leader is not None:
                release_distributed_lock(leader)
            if local_lock and _LOCAL_SCHEDULER_LOCK.locked():
                _LOCAL_SCHEDULER_LOCK.release()

    async def _dispatch_due_unlocked(self) -> None:
        now = datetime.now(UTC)
        async with SessionLocal() as session:
            await self._recover_expired_running_tasks(session, now)
            await self._recover_unpublished_claims(session, now)
            await self._recover_unpublished_analysis_runs(session, now)
            await session.commit()
            due = list(
                (
                    await session.scalars(
                        select(Task)
                        .where(
                            Task.status.in_(TASK_DISPATCHABLE_STATUSES),
                            Task.scheduled_at.is_not(None),
                            Task.scheduled_at <= now,
                        )
                        .order_by(Task.scheduled_at, Task.created_at)
                        .limit(100)
                    )
                ).all()
            )
            TASK_QUEUE_DEPTH.labels(status="due").set(len(due))
            try:
                Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2).ping()
            except (RedisError, OSError, ValueError):
                logger.warning("Live scheduler skipped due work because Redis is unavailable")
                return
            if (
                self._last_memory_maintenance_at is None
                or now - self._last_memory_maintenance_at
                >= timedelta(seconds=max(60, settings.agent_memory_cleanup_interval_seconds))
            ):
                expired = await cleanup_expired_memories(session, now=now)
                self._last_memory_maintenance_at = now
                if expired:
                    logger.info("Expired %s Agent memories during scheduler maintenance", expired)
            for task in due:
                approved_for_worker = await task_has_approved_review(session, task)
                if not approved_for_worker:
                    continue
                previous_status = task.status
                claim = await session.execute(update(Task).where(Task.id == task.id, Task.status.in_(TASK_DISPATCHABLE_STATUSES)).values(status=TaskStatus.QUEUED))
                if claim.rowcount != 1:
                    continue
                try:
                    queued = execute_tool.delay(task.type, task.params, {"request_id": task.id, "task_id": task.id, "user_id": task.created_by, "account_id": task.target_accounts[0] if task.target_accounts else None, "account_ids": task.target_accounts, "dry_run": task.dry_run, "approved": approved_for_worker, "allow_external_execution": settings.allow_existing_tool_execution})
                except (OperationalError, RedisError, OSError) as exc:
                    task.status = previous_status
                    session.add(
                        TaskExecutionEvent(
                            task_id=task.id,
                            event_type="task.queue_failed",
                            status="failed",
                            message="Scheduler 投递 Worker 失败，任务已恢复为待调度状态。",
                            payload_json={"error": str(exc)[:500]},
                        )
                    )
                    logger.warning("Could not queue due task %s: %s", task.id, exc)
                    continue
                task.params = {**(task.params or {}), "celery_task_id": queued.id}
                session.add(
                    TaskExecutionEvent(
                        task_id=task.id,
                        event_type="task.queued",
                        status=TaskStatus.QUEUED,
                        message="Scheduler 已将任务投递到 Celery 队列。",
                        payload_json={"celery_task_id": queued.id},
                    )
                )
            from app.worker.tasks import _dispatch_due_templates
            await _dispatch_due_templates(session)
            collection_run_ids = await self._queue_daily_collection(session, now)
            competitor_run_ids = await self._queue_daily_competitors(session, now)
            await session.commit()
            for run_id in collection_run_ids:
                try:
                    queued = collect_scheduled_timeline.delay(run_id)
                    run = await session.get(AnalysisRun, run_id)
                    if run is not None:
                        run.celery_task_id = queued.id
                        run.dispatch_lease_expires_at = None
                        run.raw_payload = {**(run.raw_payload or {}), "celery_task_id": queued.id}
                except Exception as exc:
                    logger.exception("Could not queue analytics collection %s", run_id)
                    run = await session.get(AnalysisRun, run_id)
                    if run is not None:
                        run.status = AnalysisRunStatus.FAILED
                        run.dispatch_lease_expires_at = None
                        run.finished_at = now
                        run.error_message = f"Could not queue collection: {str(exc)[:500]}"
            for run_id in competitor_run_ids:
                try:
                    queued = collect_competitor_timeline.delay(run_id)
                    run = await session.get(AnalysisRun, run_id)
                    if run is not None:
                        run.celery_task_id = queued.id
                        run.dispatch_lease_expires_at = None
                        run.raw_payload = {**(run.raw_payload or {}), "celery_task_id": queued.id}
                except Exception as exc:
                    logger.exception("Could not queue competitor collection %s", run_id)
                    run = await session.get(AnalysisRun, run_id)
                    if run is not None:
                        run.status = AnalysisRunStatus.FAILED
                        run.dispatch_lease_expires_at = None
                        run.finished_at = now
                        run.error_message = f"Could not queue competitor collection: {str(exc)[:500]}"
            if collection_run_ids or competitor_run_ids:
                await session.commit()

    @staticmethod
    async def _recover_expired_running_tasks(session, now: datetime) -> int:
        """Fence stale Workers; only read/generate tasks may be retried automatically."""
        rows = list(
            (
                await session.scalars(
                    select(Task)
                    .where(
                        Task.status == TaskStatus.RUNNING,
                        Task.execution_lease_expires_at.is_not(None),
                        Task.execution_lease_expires_at <= now,
                    )
                    .limit(100)
                )
            ).all()
        )
        recovered = 0
        for task in rows:
            definition = TOOL_REGISTRY.get(task.type)
            is_write = definition is not None and definition.risk_level in {"write_low", "write_high", "account"}
            task.execution_token = str(uuid4())
            task.execution_lease_expires_at = None
            task.last_heartbeat_at = now
            task.last_error = "Worker 心跳超时，任务已进入恢复流程。"
            if is_write or task.retry_count >= settings.max_task_retries:
                transition_task(task, TaskStatus.NEEDS_REVIEW, reason="stale worker with possible side effect")
                action = "needs_review"
                message = "Worker 心跳超时，因任务可能已产生外部副作用，已转人工确认。"
            else:
                transition_task(task, TaskStatus.PENDING, reason="safe stale worker recovery")
                task.retry_count += 1
                task.scheduled_at = now
                action = "retry"
                message = "Worker 心跳超时，安全任务已重新进入调度队列。"
            session.add(
                TaskExecutionEvent(
                    task_id=task.id,
                    event_type="task.stale_recovered",
                    status=task.status,
                    message=message,
                    payload_json={"recovered_at": now.isoformat(), "action": action},
                )
            )
            TASK_STALE_RECOVERIES.labels(resource="task", action=action).inc()
            recovered += 1
        return recovered

    @staticmethod
    async def _recover_unpublished_analysis_runs(session, now: datetime) -> int:
        """Fail analysis rows whose broker publish lease expired before Celery accepted them."""
        cutoff = now - timedelta(seconds=max(30, settings.analysis_dispatch_lease_seconds))
        rows = list(
            (
                await session.scalars(
                    select(AnalysisRun)
                    .where(
                        AnalysisRun.status == AnalysisRunStatus.QUEUED,
                        AnalysisRun.celery_task_id.is_(None),
                        or_(
                            AnalysisRun.dispatch_lease_expires_at <= now,
                            and_(
                                AnalysisRun.dispatch_lease_expires_at.is_(None),
                                AnalysisRun.queued_at <= cutoff,
                            ),
                        ),
                    )
                    .limit(100)
                )
            ).all()
        )
        for run in rows:
            run.status = AnalysisRunStatus.FAILED
            run.finished_at = now
            run.dispatch_lease_expires_at = None
            run.error_message = "分析任务已创建，但在投递到 Worker 前超时，请重新发起采集。"
            TASK_STALE_RECOVERIES.labels(resource="analysis_run", action="failed").inc()
        return len(rows)

    @staticmethod
    async def _recover_unpublished_claims(session, now: datetime) -> None:
        """Return abandoned QUEUED rows to the scheduler after a crash.

        The database claim and Celery publish cannot share one transaction. A
        queued row without a broker id is therefore recoverable after a short
        lease. The Worker's execution token still prevents duplicate external
        side effects when the broker message did arrive before the crash.
        """
        cutoff = now - timedelta(seconds=max(30, settings.scheduler_interval_seconds * 2))
        candidates = list(
            (
                await session.scalars(
                    select(Task).where(Task.status == TaskStatus.QUEUED, Task.updated_at <= cutoff).limit(100)
                )
            ).all()
        )
        for task in candidates:
            if str((task.params or {}).get("celery_task_id") or "").strip():
                continue
            transition_task(task, TaskStatus.PENDING, reason="queue publish recovery")
            session.add(
                TaskExecutionEvent(
                    task_id=task.id,
                    event_type="task.queue_recovered",
                    status=TaskStatus.PENDING,
                    message="检测到未完成的队列投递记录，任务已恢复为待调度状态。",
                    payload_json={"recovered_at": now.isoformat()},
                )
            )

    @staticmethod
    def _in_window(config: AnalyticsCollectionConfig, now: datetime) -> bool:
        local_now = now.astimezone(ZoneInfo("Asia/Shanghai"))
        start_hour, start_minute = (int(value) for value in config.window_start.split(":"))
        end_hour, end_minute = (int(value) for value in config.window_end.split(":"))
        start = local_now.replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)
        end = local_now.replace(hour=end_hour, minute=end_minute, second=0, microsecond=0)
        if end <= start:
            if local_now < end:
                start -= timedelta(days=1)
            else:
                end += timedelta(days=1)
        return start <= local_now <= end

    async def _queue_daily_collection(self, session, now: datetime) -> list[str]:
        config = await session.get(AnalyticsCollectionConfig, "default")
        if config is None or not config.enabled or not config.updated_by or not self._in_window(config, now):
            return []
        local_now = now.astimezone(ZoneInfo("Asia/Shanghai"))
        day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        day_end = day_start + timedelta(days=1)
        roles = list((await session.scalars(select(ManagedRole).where(ManagedRole.account_id.is_not(None)))).all())
        active = list(
            (
                await session.scalars(
                    select(AnalysisRun)
                    .where(
                        AnalysisRun.source == "web_scheduled_timeline",
                        AnalysisRun.created_at >= day_start,
                        AnalysisRun.created_at < day_end,
                    )
                    .order_by(AnalysisRun.created_at)
                )
            ).all()
        )
        queued_run_ids: list[str] = []
        for role in roles:
            for kind in ("main_post", "reply"):
                matching = [run for run in active if run.account_id == role.account_id and run.kind == kind and int((run.raw_payload or {}).get("config_version", 0)) == config.version]
                if any(run.status == AnalysisRunStatus.COMPLETED for run in matching):
                    continue
                active_run = next((run for run in matching if run.status in {AnalysisRunStatus.QUEUED, AnalysisRunStatus.IMPORTING}), None)
                if active_run is not None:
                    continue
                failures = sum(run.status == AnalysisRunStatus.FAILED for run in matching)
                if failures >= config.max_attempts:
                    continue
                if matching and matching[-1].status == AnalysisRunStatus.FAILED:
                    latest = matching[-1]
                    finished_at = _utc_datetime(latest.finished_at)
                    if finished_at and finished_at + timedelta(
                        seconds=config.retry_delay_seconds * (2 ** max(0, failures - 1))
                    ) > now:
                        continue
                run = AnalysisRun(
                    kind=kind,
                    source="web_scheduled_timeline",
                    status=AnalysisRunStatus.QUEUED,
                    requested_by=config.updated_by,
                    account_id=role.account_id,
                    raw_payload={"config_version": config.version, "attempt": failures + 1},
                    queued_at=now,
                    dispatch_attempt=1,
                    dispatch_lease_expires_at=now + timedelta(seconds=settings.analysis_dispatch_lease_seconds),
                    queue_name="browser",
                )
                session.add(run)
                await session.flush()
                queued_run_ids.append(run.id)
                active.append(run)
        return queued_run_ids

    async def _queue_daily_competitors(self, session, now: datetime) -> list[str]:
        configs = list(
            (
                await session.scalars(
                    select(CompetitorCollectionConfig).where(CompetitorCollectionConfig.enabled.is_(True))
                )
            ).all()
        )
        configs = [config for config in configs if self._in_window(config, now)]
        if not configs:
            return []
        targets = {
            target.id: target
            for target in (
                await session.scalars(
                    select(CompetitorTarget).where(CompetitorTarget.id.in_([item.competitor_id for item in configs]))
                )
            ).all()
        }
        local_now = now.astimezone(ZoneInfo("Asia/Shanghai"))
        day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        day_end = day_start + timedelta(days=1)
        active = list(
            (
                await session.scalars(
                    select(AnalysisRun)
                    .where(
                        AnalysisRun.source == "web_competitor_timeline",
                        AnalysisRun.created_at >= day_start,
                        AnalysisRun.created_at < day_end,
                    )
                    .order_by(AnalysisRun.created_at)
                )
            ).all()
        )
        queued_run_ids: list[str] = []
        for config in configs:
            target = targets.get(config.competitor_id)
            if target is None or not target.enabled:
                continue
            matching = [
                run
                for run in active
                if run.competitor_handle == target.handle
                and int((run.raw_payload or {}).get("config_version", 0)) == config.version
            ]
            if any(run.status == AnalysisRunStatus.COMPLETED for run in matching):
                continue
            if any(run.status in {AnalysisRunStatus.QUEUED, AnalysisRunStatus.IMPORTING} for run in matching):
                continue
            failures = sum(run.status == AnalysisRunStatus.FAILED for run in matching)
            if failures >= config.max_attempts:
                continue
            if matching and matching[-1].status == AnalysisRunStatus.FAILED:
                latest = matching[-1]
                finished_at = _utc_datetime(latest.finished_at)
                retry_at = finished_at + timedelta(
                    seconds=config.retry_delay_seconds * (2 ** max(0, failures - 1))
                ) if finished_at else None
                if retry_at and retry_at > now:
                    continue
            run = AnalysisRun(
                kind="competitor",
                source="web_competitor_timeline",
                status=AnalysisRunStatus.QUEUED,
                requested_by=config.updated_by,
                account_id=config.account_id,
                competitor_handle=target.handle,
                raw_payload={
                    "competitor_id": target.id,
                    "config_version": config.version,
                    "attempt": failures + 1,
                },
                queued_at=now,
                dispatch_attempt=1,
                dispatch_lease_expires_at=now + timedelta(seconds=settings.analysis_dispatch_lease_seconds),
                queue_name="browser",
            )
            session.add(run)
            await session.flush()
            queued_run_ids.append(run.id)
            active.append(run)
        return queued_run_ids
