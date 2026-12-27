import asyncio
import json
import logging
import re
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from kombu.exceptions import OperationalError
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.metrics import TASK_EXECUTIONS, TASK_LEASE_REFRESHES, TASK_RETRIES
from app.core.permissions import accessible_account_ids, effective_permission_codes
from app.core.statuses import (
    TASK_DISPATCHABLE_STATUSES,
    AnalysisRunStatus,
    TaskStatus,
)
from app.db import SessionLocal
from app.models import (
    AccountPolicy,
    AnalysisRun,
    AnalyticsCollectionConfig,
    ApprovalRequest,
    AuditLog,
    BrowserProfile,
    CompetitorCollectionConfig,
    CompetitorTarget,
    ContentItem,
    ManagedRole,
    MetricsDaily,
    RoleMediaAsset,
    SocialActionEvent,
    Task,
    TaskExecutionEvent,
    TaskTemplate,
    ToolInvocation,
    User,
    XAccount,
)
from app.services.analysis import import_analysis_items
from app.services.approval_policy import task_has_approved_review, task_requires_approval
from app.services.controls import get_emergency_stop
from app.services.locks import (
    AccountLockError,
    account_locks,
    release_distributed_lock,
    reserve_daily_quota,
    try_acquire_distributed_lock,
)
from app.services.reply_runtime import read_reply_runtime
from app.services.role_region import normalize_role_region
from app.services.task_lifecycle import transition_task
from app.services.task_scheduling import find_template_task_conflict
from app.tools.adapters import execute_registered_tool
from app.tools.base import ToolContext
from app.tools.registry import TOOL_REGISTRY
from app.tools.social_timeline_collect import collect_timeline
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)

SENSITIVE_KEY_PARTS = ("token", "cookie", "password", "secret", "authorization", "api_key")
BROWSER_TOOL_NAMES = frozenset(
    name for name, definition in TOOL_REGISTRY.items() if definition.requires_browser
)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key).lower()
            result[str(key)] = "[REDACTED]" if any(part in key_text for part in SENSITIVE_KEY_PARTS) else redact(item)
        return result
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return re.sub(r"(?i)(bearer\s+|sk-[A-Za-z0-9._-]{12,})[^\s\"']*", "[REDACTED]", value)
    return value


async def _task_skip_reason(task_id: str | None) -> dict[str, Any] | None:
    """Structured skip result for tasks cancelled or paused before execution."""
    if not task_id:
        return None
    async with SessionLocal() as session:
        task = await session.get(Task, task_id)
        if task is None or task.status not in {TaskStatus.CANCELLED, TaskStatus.PAUSED}:
            return None
        if task.status == TaskStatus.PAUSED:
            return {"success": False, "error_code": "TASK_PAUSED", "message": "Task was paused before execution"}
        return {"success": False, "error_code": "TASK_CANCELLED", "message": "Task was cancelled before execution"}


async def _worker_task_approval(task_id: str | None, context_approved: bool) -> bool:
    """Resolve approval from persistence for API-created tasks."""
    if not task_id:
        return context_approved
    async with SessionLocal() as session:
        task = await session.get(Task, task_id)
        if task is None:
            return False
        return await task_has_approved_review(session, task)


async def _claim_task_execution(task_id: str | None) -> tuple[bool, str | None, str | None]:
    """Atomically claim a queued task before invoking an external tool."""
    if not task_id:
        return True, None, None
    token = str(uuid4())
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        claim = await session.execute(
            update(Task)
            .where(
                Task.id == task_id,
                Task.status.in_((TaskStatus.PENDING, TaskStatus.APPROVED, TaskStatus.QUEUED)),
            )
            .values(
                status=TaskStatus.RUNNING,
                execution_token=token,
                execution_attempt=Task.execution_attempt + 1,
                execution_lease_expires_at=now + timedelta(seconds=settings.task_execution_lease_seconds),
                last_heartbeat_at=now,
                last_error=None,
            )
        )
        if claim.rowcount != 1:
            task = await session.get(Task, task_id)
            if task is None:
                return False, "TASK_NOT_FOUND", None
            if task.status in {TaskStatus.CANCELLED, TaskStatus.PAUSED}:
                return False, f"TASK_{str(task.status).upper()}", None
            # A second Celery delivery must never execute the external action.
            return False, "TASK_ALREADY_CLAIMED", None
        task = await session.get(Task, task_id)
        if task is not None:
            session.add(
                AuditLog(
                    actor_id=task.created_by,
                    action="task.execution_started",
                    resource_type="task",
                    resource_id=task.id,
                    metadata_json={"type": task.type, "execution_token": token},
                )
            )
            session.add(
                TaskExecutionEvent(
                    task_id=task.id,
                    event_type="task.execution_started",
                    status=TaskStatus.RUNNING,
                    message="Worker 已原子领取任务并开始执行。",
                    payload_json={"type": task.type, "execution_token": token},
                )
            )
        await session.commit()
    return True, None, token


async def _refresh_task_lease(task_id: str, execution_token: str) -> bool:
    """Extend a task lease only for the Worker that currently owns it."""
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        result = await session.execute(
            update(Task)
            .where(
                Task.id == task_id,
                Task.status == TaskStatus.RUNNING,
                Task.execution_token == execution_token,
            )
            .values(
                last_heartbeat_at=now,
                execution_lease_expires_at=now + timedelta(seconds=settings.task_execution_lease_seconds),
            )
        )
        await session.commit()
        refreshed = result.rowcount == 1
    TASK_LEASE_REFRESHES.labels(result="ok" if refreshed else "fenced").inc()
    return refreshed


async def _execute_registered_tool_with_heartbeat(
    tool_name: str,
    params: dict[str, Any],
    context: ToolContext,
    task_id: str | None,
    execution_token: str | None,
):
    """Run a blocking adapter while extending the database execution lease."""
    if not task_id or not execution_token:
        return await asyncio.to_thread(execute_registered_tool, tool_name, params, context)

    stop = asyncio.Event()

    async def heartbeat_loop() -> None:
        while True:
            try:
                await asyncio.wait_for(
                    stop.wait(), timeout=max(5, settings.task_execution_heartbeat_seconds)
                )
                return
            except TimeoutError:
                try:
                    refreshed = await _refresh_task_lease(task_id, execution_token)
                except (SQLAlchemyError, OSError, RedisError) as exc:
                    logger.warning("Could not refresh execution lease for %s: %s", task_id, exc)
                    return
                if not refreshed:
                    return

    heartbeat_task = asyncio.create_task(heartbeat_loop(), name=f"task-heartbeat-{task_id}")
    try:
        return await asyncio.to_thread(execute_registered_tool, tool_name, params, context)
    finally:
        stop.set()
        await heartbeat_task


async def _resolve_worker_permissions(task_id: str | None, user_id: str | None) -> tuple[str, ...] | None:
    """Resolve RBAC permissions at execution time for task-backed calls."""
    if not task_id or not user_id or str(user_id) in {"worker", "system", "scheduler"}:
        return None
    async with SessionLocal() as session:
        return await effective_permission_codes(session, str(user_id))


async def _worker_account_scope(
    task_id: str | None, user_id: str | None, account_ids: list[str] | tuple[str, ...] | None
) -> bool:
    if not task_id or not user_id or str(user_id) in {"worker", "system", "scheduler"}:
        return True
    requested = {str(item).strip() for item in (account_ids or []) if str(item).strip()}
    if not requested:
        return True
    async with SessionLocal() as session:
        user = await session.get(User, str(user_id))
        if user is None:
            return False
        allowed = await accessible_account_ids(session, user)
        return requested.issubset(allowed)


async def _account_action_limits(tool_name: str, account_ids: list[str]) -> dict[str, int]:
    action_by_tool = {
        "x.post.publish": ("posts", settings.default_daily_post_limit),
        "x.reply.publish": ("replies", settings.default_daily_reply_limit),
        "x.engagement.run": ("likes", settings.default_daily_like_limit),
    }
    action_default = action_by_tool.get(tool_name)
    if action_default is None:
        return {}
    action, default_limit = action_default
    async with SessionLocal() as session:
        policies = list(
            (
                await session.scalars(select(AccountPolicy).where(AccountPolicy.account_id.in_(account_ids)))
            ).all()
        )
    by_account = {str(item.account_id): item for item in policies}
    limits: dict[str, int] = {}
    for account_id in account_ids:
        policy = by_account.get(str(account_id))
        configured = (policy.limits or {}) if policy is not None else {}
        value = configured.get(action)
        if value is None:
            value = configured.get({"posts": "daily_post_limit", "replies": "daily_reply_limit", "likes": "daily_like_limit"}[action])
        try:
            limits[str(account_id)] = int(value if value is not None else default_limit)
        except (TypeError, ValueError):
            limits[str(account_id)] = int(default_limit)
    return limits


async def _browser_profile_gate(
    tool_name: str, params: dict[str, Any], context: dict[str, Any]
) -> dict[str, Any] | None:
    """Require every browser task account to have one active controlled profile."""
    definition = TOOL_REGISTRY.get(tool_name)
    if definition is None or not definition.requires_browser:
        return None
    # Dry-run and local adapter simulations do not need a live browser profile.
    # Enforce the binding only when the worker is explicitly allowed to invoke
    # the external browser runtime.
    if not bool(context.get("allow_external_execution", False)):
        return None
    account_ids = context.get("account_ids") or params.get("account_ids") or []
    if not account_ids and isinstance(params.get("drafts"), list):
        account_ids = [item.get("account_id") for item in params["drafts"] if isinstance(item, dict)]
    if isinstance(account_ids, str):
        account_ids = [account_ids]
    account_ids = sorted({str(item).strip() for item in account_ids if str(item).strip()})
    if not account_ids:
        return {"success": False, "error_code": "ACCOUNT_REQUIRED", "message": "Browser tasks require target accounts"}
    async with SessionLocal() as session:
        accounts = list((await session.scalars(select(XAccount).where(XAccount.id.in_(account_ids)))).all())
        profiles = list(
            (
                await session.scalars(
                    select(BrowserProfile).where(BrowserProfile.account_id.in_(account_ids))
                )
            ).all()
        )
    by_account_record = {str(account.id): account for account in accounts}
    missing_accounts = [account_id for account_id in account_ids if account_id not in by_account_record]
    if missing_accounts:
        return {
            "success": False,
            "error_code": "WEB_ACCOUNT_NOT_FOUND",
            "message": f"Web account not found: {', '.join(missing_accounts)}",
        }
    paused_accounts = {
        account_id: str(by_account_record[account_id].status)
        for account_id in account_ids
        if str(by_account_record[account_id].status) != "active"
    }
    if paused_accounts:
        return {
            "success": False,
            "error_code": "WEB_ACCOUNT_DISABLED",
            "message": "Web account is paused or disabled",
            "data": {"accounts": paused_accounts},
        }
    by_account = {str(profile.account_id): profile for profile in profiles if profile.account_id}
    missing = [account_id for account_id in account_ids if account_id not in by_account]
    if missing:
        return {
            "success": False,
            "error_code": "BROWSER_PROFILE_NOT_BOUND",
            "message": f"No browser profile is bound to account(s): {', '.join(missing)}",
        }
    unhealthy = {
        account_id: by_account[account_id].status
        for account_id in account_ids
        if by_account[account_id].status != "active"
    }
    if unhealthy:
        return {
            "success": False,
            "error_code": "BROWSER_PROFILE_UNHEALTHY",
            "message": "Browser profile is not active for one or more accounts",
            "data": {"profiles": unhealthy},
        }
    requested_profile_id = str(params.get("browser_profile_id", "")).strip()
    if requested_profile_id and len(account_ids) == 1 and by_account[account_ids[0]].id != requested_profile_id:
        return {
            "success": False,
            "error_code": "BROWSER_PROFILE_MISMATCH",
            "message": "Requested browser profile is not bound to the target account",
        }
    return None


async def _enrich_browser_params(tool_name: str, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Resolve account-bound BitBrowser profiles for Selenium/CDP runners."""
    if tool_name not in {"x.reply.draft", "x.reply.publish", "x.browser.collect"}:
        return params
    account_ids = context.get("account_ids") or params.get("account_ids") or []
    if isinstance(account_ids, str):
        account_ids = [account_ids]
    normalized = list(dict.fromkeys(str(item).strip() for item in account_ids if str(item).strip()))
    if not normalized:
        return params
    async with SessionLocal() as session:
        profiles = list((await session.scalars(
            select(BrowserProfile).where(
                BrowserProfile.provider == "bitbrowser",
                BrowserProfile.account_id.in_(normalized),
            )
        )).all())
        accounts = list((await session.scalars(select(XAccount).where(XAccount.id.in_(normalized)))).all())
        roles = list((await session.scalars(select(ManagedRole).where(ManagedRole.account_id.in_(normalized)))).all())
    account_by_id = {item.id: item for item in accounts}
    role_by_account = {item.account_id: item for item in roles if item.account_id}
    profiles_by_account = {item.account_id: item for item in profiles if item.account_id}
    browser_profiles = []
    for account_id in normalized:
        profile = profiles_by_account.get(account_id)
        if profile is None:
            continue
        account = account_by_id.get(account_id)
        role = role_by_account.get(account_id)
        browser_profiles.append({
            "account_id": account_id,
            "account_handle": account.username if account else "",
            "profile_id": profile.profile_id,
            "cdp_endpoint": profile.cdp_endpoint or "",
            "name": profile.name,
            "persona": role.persona if role else "",
            "language": role.language if role else "en",
            "region": role.region if role else "",
        })
    return {**params, "browser_profiles": browser_profiles}


async def _enrich_engagement_params(tool_name: str, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Map Web accounts to a task-local engagement registry."""
    if tool_name != "x.engagement.run":
        return params
    account_ids = context.get("account_ids") or params.get("account_ids") or []
    if isinstance(account_ids, str):
        account_ids = [account_ids]
    normalized = [str(account_id).strip() for account_id in account_ids if str(account_id).strip()]
    if not normalized:
        return params
    async with SessionLocal() as session:
        profiles = list(
            (
                await session.scalars(
                    select(BrowserProfile).where(BrowserProfile.account_id.in_(normalized))
                )
            ).all()
        )
        accounts = list((await session.scalars(select(XAccount).where(XAccount.id.in_(normalized)))).all())
    by_account = {profile.account_id: profile for profile in profiles if profile.account_id}
    if any(account_id not in by_account for account_id in normalized):
        return params
    account_by_id = {account.id: account for account in accounts}
    request_id = str(context.get("request_id") or "web-task")
    task_root = Path(settings.web_runtime_root).resolve() / "tasks" / request_id
    task_root.mkdir(parents=True, exist_ok=True)
    registry_path = task_root / "engagement_accounts.json"
    registry = {
        "bitBrowserApiUrl": settings.bitbrowser_api_url,
        "accounts": [
            {
                "accountId": by_account[account_id].name,
                "windowName": by_account[account_id].name,
                "profileId": by_account[account_id].profile_id,
                "accountHandle": account_by_id.get(account_id).username if account_by_id.get(account_id) else "",
                "enabled": True,
            }
            for account_id in normalized
        ],
    }
    registry_path.write_text(json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        **params,
        "account_ids": [by_account[account_id].name for account_id in normalized],
        "account_registry_path": str(registry_path),
        "web_runtime_root": str(task_root / "runtime"),
        "web_profile_lock_root": str(task_root / "profile-locks"),
    }


async def _enrich_post_role_params(tool_name: str, params: dict[str, Any]) -> dict[str, Any]:
    """Create a Web-owned role snapshot for the legacy publisher."""
    if tool_name != "x.post.publish":
        return params
    managed_role_id = str(params.get("managed_role_id") or params.get("role_id", "")).strip()
    if not managed_role_id:
        return params
    async with SessionLocal() as session:
        role = await session.get(ManagedRole, managed_role_id)
        if role is None:
            return params
        account = await session.get(XAccount, role.account_id) if role.account_id else None
        account_metadata = account.metadata_json if account and isinstance(account.metadata_json, dict) else {}
        region = normalize_role_region(role.region, account_metadata.get("region"))
        if region and role.region != region:
            role.region = region
            await session.commit()
    if not region:
        return {**params, "role_region_missing": True}
    task_root = Path(settings.web_runtime_root).resolve() / "tasks" / str(params.get("request_id") or "web-task")
    task_root.mkdir(parents=True, exist_ok=True)
    role_config_path = task_root / "roles.json"
    role_config_path.write_text(
        json.dumps(
            {
                "roles": [
                    {
                        "roleId": role.role_id,
                        "roleName": role.name,
                        "persona": role.persona,
                        "region": region,
                        "language": role.language,
                        "xAccount": f"@{role.x_account.lstrip('@')}" if role.x_account else "",
                        "bitBrowserProfileId": role.profile_id,
                        "materialRoot": str(Path(settings.media_root).resolve()),
                        "dailyPostLimit": 1,
                        "enabled": True,
                    }
                ]
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return {
        **params,
        "request_id": str(params.get("request_id") or ""),
        "role_id": role.role_id,
        "managed_role_id": role.id,
        "web_role_config_path": str(role_config_path),
    }


async def persist_result(
    task_id: str | None,
    tool_name: str,
    params: dict[str, Any],
    context: dict[str, Any],
    result: dict[str, Any],
) -> None:
    if not task_id:
        return
    async with SessionLocal() as session:  # type: AsyncSession
        task = await session.get(Task, task_id)
        if task is None:
            return
        expected_token = str(context.get("execution_token") or "").strip()
        if expected_token and task.execution_token != expected_token:
            logger.warning("Ignoring stale result for task %s from execution token %s", task_id, expected_token)
            return
        reply_runtime = (
            read_reply_runtime(task_id, settings.web_runtime_root)
            if tool_name in {"x.reply.draft", "x.reply.publish"}
            else {"published": 0, "total": 0, "draft_count": 0, "published_by_account": {}}
        )
        if tool_name == "x.reply.publish":
            result_metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else {}
            drafts = params.get("drafts") if isinstance(params.get("drafts"), list) else []
            posted = int(result_metrics.get("posted", 0) or 0)
            total = int(result_metrics.get("total", len(drafts)) or len(drafts))
            synthetic: dict[str, dict[str, datetime]] = {}
            confirmed = result_metrics.get("published_drafts")
            if not isinstance(confirmed, list):
                result_data = result.get("data") if isinstance(result.get("data"), dict) else {}
                confirmed = result_data.get("published") if isinstance(result_data.get("published"), list) else []
            for draft in confirmed:
                if not isinstance(draft, dict):
                    continue
                account_id = str(draft.get("account_id") or "").strip()
                target_id = str(draft.get("target_post_id") or "").strip()
                if account_id and target_id:
                    synthetic.setdefault(account_id, {})[target_id] = datetime.now(UTC)
            reply_runtime = {
                **reply_runtime,
                "published": max(int(reply_runtime.get("published", 0) or 0), posted),
                "total": max(int(reply_runtime.get("total", 0) or 0), total),
                "draft_count": max(int(reply_runtime.get("draft_count", 0) or 0), len(drafts)),
                "published_by_account": {**reply_runtime.get("published_by_account", {}), **synthetic},
            }
        cancelled = result.get("error_code") == "TASK_CANCELLED" or task.status == TaskStatus.CANCELLED
        needs_review = result.get("error_code") == "RESULT_UNCONFIRMED"
        success = bool(result.get("success"))
        retryable_errors = {
            "ACCOUNT_BUSY",
            "ACCOUNT_LOCK_UNAVAILABLE",
            "BITBROWSER_UNREACHABLE",
            "CDP_NOT_READY",
            "PROFILE_BUSY",
            "TOOL_TIMEOUT",
            "TOOL_UNAVAILABLE",
            "REDIS_UNAVAILABLE",
            "QUOTA_UNAVAILABLE",
        }
        error_code = str(result.get("error_code") or "").strip()
        if (
            not success
            and not cancelled
            and not needs_review
            and error_code in retryable_errors
            and task.retry_count < settings.max_task_retries
        ):
            task.retry_count += 1
            delay = settings.retry_backoff_base_seconds * (2 ** max(0, task.retry_count - 1))
            transition_task(task, TaskStatus.PENDING, reason="retryable worker failure")
            task.scheduled_at = datetime.now(UTC) + timedelta(seconds=delay)
            task.last_error = str(redact(result.get("message") or error_code or "Task failed"))[:1000]
            task.execution_token = None
            task.execution_lease_expires_at = None
            task.last_heartbeat_at = None
            session.add(
                ToolInvocation(
                    task_id=task_id,
                    tool_name=tool_name,
                    tool_version=TOOL_REGISTRY.get(tool_name).version if tool_name in TOOL_REGISTRY else "unknown",
                    params_summary=redact(params),
                    result_summary=redact(result),
                    status="retry_waiting",
                )
            )
            session.add(
                TaskExecutionEvent(
                    task_id=task.id,
                    event_type="task.retry_scheduled",
                    status=TaskStatus.PENDING,
                    message=f"检测到临时错误，将在 {delay:.0f} 秒后重试。",
                    payload_json={"error_code": error_code, "retry_count": task.retry_count, "delay_seconds": delay},
                )
            )
            TASK_EXECUTIONS.labels(tool=tool_name, status="retry_waiting").inc()
            TASK_RETRIES.labels(tool=tool_name, error_code=error_code).inc()
            await session.commit()
            return
        partial_reply = (
            tool_name in {"x.reply.draft", "x.reply.publish"}
            and int(reply_runtime.get("published", 0) or 0) > 0
            and int(reply_runtime.get("total", 0) or 0) > int(reply_runtime.get("published", 0) or 0)
        )
        final_status = (
            TaskStatus.PARTIAL_SUCCESS
            if partial_reply
            else TaskStatus.CANCELLED
            if cancelled
            else TaskStatus.NEEDS_REVIEW
            if needs_review
            else TaskStatus.SUCCESS
            if success
            else TaskStatus.FAILED
        )
        transition_task(task, final_status, reason="worker result")
        task.last_error = (
            str(task.last_error or redact(result.get("message") or result.get("error_code") or "Task was cancelled"))[:1000]
            if cancelled
            else None
            if success
            else str(redact(result.get("message") or result.get("error_code") or "Tool execution failed"))[:1000]
        )
        if task.status in {
            TaskStatus.SUCCESS,
            TaskStatus.PARTIAL_SUCCESS,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.NEEDS_REVIEW,
        }:
            task.execution_lease_expires_at = None
            task.last_heartbeat_at = datetime.now(UTC)
        if tool_name in {"x.reply.draft", "x.reply.publish"}:
            execution_summary = {
                "drafted": int(reply_runtime.get("draft_count", 0) or 0),
                "total": int(reply_runtime.get("total", 0) or 0),
                "published": int(reply_runtime.get("published", 0) or 0),
                "partial": partial_reply,
                "termination": "cancelled" if cancelled else "failed" if not success else "success",
            }
            task.params = {**task.params, "execution_summary": execution_summary}
            account_ids = context.get("account_ids") or params.get("account_ids") or task.target_accounts or []
            if isinstance(account_ids, str):
                account_ids = [account_ids]
            normalized_account_ids = [str(item).strip() for item in account_ids if str(item).strip()]
            account_by_name = {}
            if normalized_account_ids:
                profiles = list(
                    (
                        await session.scalars(
                            select(BrowserProfile).where(BrowserProfile.account_id.in_(normalized_account_ids))
                        )
                    ).all()
                )
                account_by_name = {str(profile.name): str(profile.account_id) for profile in profiles if profile.account_id}
            for account_name, target_dates in (reply_runtime.get("published_by_account") or {}).items():
                account_id = (
                    account_name
                    if account_name in normalized_account_ids
                    else normalized_account_ids[0]
                    if len(normalized_account_ids) == 1
                    else account_by_name.get(account_name)
                )
                if not account_id:
                    continue
                for target_id, occurred_at in target_dates.items():
                    existing = await session.scalar(
                        select(SocialActionEvent).where(
                            SocialActionEvent.task_id == task_id,
                            SocialActionEvent.account_id == account_id,
                            SocialActionEvent.action_type == "comment",
                            SocialActionEvent.target_platform_id == target_id,
                        )
                    )
                    if existing is not None:
                        continue
                    session.add(
                        SocialActionEvent(
                            task_id=task_id,
                            account_id=account_id,
                            action_type="comment",
                            target_platform_id=target_id,
                            metric_date=occurred_at.date().isoformat(),
                            status="success",
                            occurred_at=occurred_at,
                            source_event_id=f"reply:{task_id}:{account_id}:{target_id}",
                            metadata_json={"account_name": account_name},
                        )
                    )
        if tool_name == "x.post.publish":
            content_id = str(params.get("content_id", "")).strip()
            content = await session.get(ContentItem, content_id) if content_id else None
            if content is not None:
                if success and not bool(context.get("dry_run", True)):
                    content.status = "published"
                    media_asset_id = str((content.metadata_json or {}).get("media_asset_id", "")).strip()
                    if media_asset_id:
                        asset = await session.get(RoleMediaAsset, media_asset_id)
                        if asset is not None:
                            asset.used = True
                elif not cancelled and not needs_review and not bool(context.get("dry_run", True)):
                    content.status = "failed"
            if success and not bool(context.get("dry_run", True)) and not task.params.get("metrics_recorded"):
                account_ids = context.get("account_ids") or task.target_accounts or [params.get("account_id", "")]
                if isinstance(account_ids, str):
                    account_id = account_ids.strip()
                else:
                    account_id = str(account_ids[0]).strip() if account_ids else ""
                if account_id:
                    metric_date = datetime.now(UTC).date().isoformat()
                    metric = await session.scalar(
                        select(MetricsDaily).where(
                            MetricsDaily.account_id == account_id,
                            MetricsDaily.metric_date == metric_date,
                        )
                    )
                    if metric is None:
                        metric = MetricsDaily(account_id=account_id, metric_date=metric_date, posts=1)
                        session.add(metric)
                    else:
                        metric.posts += 1
                    task.params = {**task.params, "metrics_recorded": True}
        session.add(
            ToolInvocation(
                task_id=task_id,
                tool_name=tool_name,
                tool_version=TOOL_REGISTRY.get(tool_name).version if tool_name in TOOL_REGISTRY else "unknown",
                params_summary=redact(params),
                result_summary=redact(result),
                status=(
                    TaskStatus.CANCELLED
                    if cancelled
                    else TaskStatus.NEEDS_REVIEW
                    if needs_review
                    else TaskStatus.SUCCESS
                    if success
                    else TaskStatus.FAILED
                ),
            )
        )
        event_status = (
            TaskStatus.CANCELLED
            if cancelled
            else TaskStatus.NEEDS_REVIEW
            if needs_review
            else TaskStatus.SUCCESS
            if success
            else TaskStatus.FAILED
        )
        session.add(
            TaskExecutionEvent(
                task_id=task.id,
                event_type="tool.completed",
                status=event_status,
                message=str(result.get("message") or result.get("error_code") or "工具执行完成")[:1000],
                payload_json=redact(
                    {
                        "tool_name": tool_name,
                        "error_code": result.get("error_code"),
                        "metrics": result.get("metrics", {}),
                    }
                ),
            )
        )
        TASK_EXECUTIONS.labels(tool=tool_name, status=str(event_status)).inc()
        await session.commit()


@celery_app.task(bind=True, name="x_agent_ops.execute_tool", autoretry_for=(TimeoutError,))
def execute_tool(self: Any, tool_name: str, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Execute one registered adapter and persist the result for auditability."""
    task_id = str(context.get("task_id") or context.get("request_id") or "") or None
    approval_granted = asyncio.run(
        _worker_task_approval(task_id, bool(context.get("approved", False)))
    )
    if task_id and not asyncio.run(
        _worker_account_scope(task_id, str(context.get("user_id") or ""), context.get("account_ids"))
    ):
        return {
            "success": False,
            "error_code": "ACCOUNT_SCOPE_DENIED",
            "message": "任务执行人的账号范围已发生变化，Worker 已拒绝执行。",
        }
    execution_token: str | None = None
    if approval_granted or not task_id:
        claimed, claim_error, execution_token = asyncio.run(_claim_task_execution(task_id))
        if not claimed:
            # Do not call persist_result here: a duplicate delivery must not
            # overwrite the result produced by the Worker that owns the claim.
            return {
                "success": False,
                "error_code": claim_error or "TASK_ALREADY_CLAIMED",
                "message": "任务已经被其他 Worker 领取，当前投递已安全跳过。",
            }
        context = {**context, "execution_token": execution_token}
    definition = TOOL_REGISTRY.get(tool_name)
    if definition is None:
        output = {"success": False, "error_code": "TOOL_NOT_REGISTERED", "message": tool_name}
    elif (
        definition.risk_level in {"write_low", "write_high", "account"}
        and not approval_granted
        and not bool(context.get("dry_run", True))
    ):
        output = {"success": False, "error_code": "APPROVAL_REQUIRED", "message": "Task is not approved"}
    elif (
        definition.risk_level in {"write_low", "write_high", "account"}
        and not bool(context.get("dry_run", True))
        and get_emergency_stop()[0]
    ):
        output = {"success": False, "error_code": "EMERGENCY_STOP_ACTIVE", "message": "External writes are stopped"}
    elif (
        definition.risk_level in {"write_low", "write_high", "account"}
        and not bool(context.get("dry_run", True))
        and (settings.global_dry_run or not settings.global_write_enabled)
    ):
        output = {"success": False, "error_code": "GLOBAL_WRITE_DISABLED", "message": "Global live execution is disabled"}
    elif (skip := asyncio.run(_task_skip_reason(task_id))) is not None:
        output = skip
    else:
        browser_gate = asyncio.run(_browser_profile_gate(tool_name, params, context))
        if browser_gate:
            try:
                asyncio.run(persist_result(task_id, tool_name, params, context, browser_gate))
            except (SQLAlchemyError, RuntimeError) as exc:
                logger.warning("Could not persist browser profile gate result for %s: %s", task_id, exc)
            return browser_gate
        effective_dry_run = bool(context.get("dry_run", True) or settings.global_dry_run)
        resolved_permissions = context.get("permissions")
        if resolved_permissions is None:
            resolved_permissions = asyncio.run(
                _resolve_worker_permissions(task_id, str(context.get("user_id") or ""))
            )
        if resolved_permissions is not None:
            context = {**context, "permissions": list(resolved_permissions)}
        account_ids = context.get("account_ids") or params.get("account_ids") or []
        if isinstance(account_ids, str):
            account_ids = [account_ids]
        request_id = str(context.get("request_id", getattr(self, "request", "worker")))
        try:
            external_enabled = bool(context.get("allow_external_execution", False)) and settings.allow_existing_tool_execution
            if external_enabled and not effective_dry_run and tool_name in {
                "x.post.publish",
                "x.reply.publish",
                "x.engagement.run",
            }:
                limits = asyncio.run(_account_action_limits(tool_name, list(account_ids)))
                action_name = {
                    "x.post.publish": "posts",
                    "x.reply.publish": "replies",
                    "x.engagement.run": "likes",
                }[tool_name]
                for account_id in limits:
                    reserve_daily_quota(account_id, action_name, limits[account_id], request_id)
            with account_locks(
                list(account_ids) if isinstance(account_ids, list) else [],
                request_id,
            ) if (
                bool(context.get("allow_external_execution", False))
                and (definition.risk_level in {"write_low", "write_high", "account"} or definition.requires_browser)
            ) else nullcontext():
                if (skip := asyncio.run(_task_skip_reason(task_id))) is not None:
                    output = skip
                else:
                    params = {**params, "request_id": request_id}
                    params = asyncio.run(_enrich_post_role_params(tool_name, params))
                    params = asyncio.run(_enrich_engagement_params(tool_name, params, context))
                    params = asyncio.run(_enrich_browser_params(tool_name, params, context))
                    result = asyncio.run(
                        _execute_registered_tool_with_heartbeat(
                            tool_name,
                            params,
                            ToolContext(
                                request_id=request_id,
                                user_id=str(context.get("user_id", "worker")),
                                account_id=context.get("account_id"),
                                account_ids=tuple(
                                    str(item).strip()
                                    for item in account_ids
                                    if str(item).strip()
                                ),
                                dry_run=effective_dry_run,
                                approved=approval_granted,
                                allow_external_execution=(
                                    bool(context.get("allow_external_execution", False))
                                    and settings.allow_existing_tool_execution
                                ),
                                permissions=(
                                    tuple(str(item) for item in context.get("permissions", []) or [])
                                    if context.get("permissions") is not None
                                    else None
                                ),
                            ),
                            task_id,
                            execution_token,
                        )
                    )
                    output = {"success": result.success, "data": result.data, "error_code": result.error_code, "message": result.message, "metrics": result.metrics}
        except AccountLockError as exc:
            output = {"success": False, "error_code": exc.code, "message": str(exc)}
    try:
        asyncio.run(persist_result(task_id, tool_name, params, context, output))
    except (SQLAlchemyError, RuntimeError) as exc:
        # The tool result remains available to Celery if the audit database is temporarily down.
        logger.warning("Could not persist tool result for %s: %s", task_id, exc)
    return output


async def _persist_analysis_import(
    run_id: str,
    user_id: str,
    items: list[dict[str, Any]],
    raw_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    async with SessionLocal() as session:
        run = await session.get(AnalysisRun, run_id)
        if run is None or run.requested_by != user_id:
            return {"success": False, "error_code": "ANALYSIS_RUN_NOT_FOUND"}
        try:
            counts = await import_analysis_items(session, run, items, raw_payload)
            session.add(
                AuditLog(
                    actor_id=user_id,
                    action="analysis_run.imported_by_worker",
                    resource_type="analysis_run",
                    resource_id=run.id,
                    metadata_json={"imported": counts.imported, "skipped": counts.skipped},
                )
            )
            await session.commit()
            return {
                "success": True,
                "run_id": run.id,
                "imported": counts.imported,
                "skipped": counts.skipped,
                "item_count": counts.item_count,
                "status": run.status,
            }
        except (SQLAlchemyError, TypeError, ValueError, RuntimeError) as exc:
            await session.rollback()
            failed = await session.get(AnalysisRun, run_id)
            if failed is not None:
                failed.status = AnalysisRunStatus.FAILED
                failed.error_message = str(exc)[:900]
                await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "ANALYSIS_IMPORT_FAILED", "message": str(exc)}


async def _persist_collected_analysis(
    run_id: str,
    user_id: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Collect browser candidates through the registered read-only adapter."""
    async with SessionLocal() as session:
        run = await session.get(AnalysisRun, run_id)
        if run is None or run.requested_by != user_id:
            return {"success": False, "run_id": run_id, "error_code": "ANALYSIS_RUN_NOT_FOUND"}
        account_ids = params.get("account_ids") or ([run.account_id] if run.account_id else [])
        if isinstance(account_ids, str):
            account_ids = [account_ids]
        if not isinstance(account_ids, list) or not account_ids:
            run.status = AnalysisRunStatus.FAILED
            run.error_message = "At least one account is required for browser collection"
            await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "ACCOUNT_REQUIRED"}
        if not run.account_id or {str(item) for item in account_ids} != {run.account_id}:
            run.status = AnalysisRunStatus.FAILED
            run.error_message = "Collection account must match the analysis run account"
            await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "ACCOUNT_SCOPE_INVALID"}
        try:
            browser_gate = await _browser_profile_gate(
                "x.browser.collect", {**params, "account_ids": account_ids}, {"account_ids": account_ids}
            )
            if browser_gate:
                run.status = AnalysisRunStatus.FAILED
                run.error_message = str(browser_gate.get("message") or browser_gate.get("error_code"))[:900]
                session.add(
                    AuditLog(
                        actor_id=user_id,
                        action="analysis_run.collection_failed",
                        resource_type="analysis_run",
                        resource_id=run.id,
                        metadata_json={"error_code": browser_gate.get("error_code")},
                    )
                )
                await session.commit()
                return {"success": False, "run_id": run_id, **browser_gate}
            collection_params = await _enrich_browser_params(
                "x.browser.collect",
                {**params, "account_ids": account_ids},
                {"account_ids": account_ids, "request_id": run.id},
            )
            result = execute_registered_tool(
                "x.browser.collect",
                collection_params,
                ToolContext(
                    request_id=run.id,
                    user_id=user_id,
                    account_id=str(account_ids[0]),
                    dry_run=True,
                    allow_external_execution=settings.allow_existing_tool_execution,
                ),
            )
            if not result.success:
                run.status = AnalysisRunStatus.FAILED
                run.error_message = (result.message or result.error_code or "Collection failed")[:900]
                session.add(
                    AuditLog(
                        actor_id=user_id,
                        action="analysis_run.collection_failed",
                        resource_type="analysis_run",
                        resource_id=run.id,
                        metadata_json={"error_code": result.error_code},
                    )
                )
                await session.commit()
                return {"success": False, "run_id": run_id, "error_code": result.error_code, "message": result.message}
            collection = result.data.get("collection", {})
            items: list[dict[str, Any]] = []
            for account_result in collection.get("accounts", []):
                if not isinstance(account_result, dict):
                    continue
                account_id = str(account_result.get("account_id", ""))
                for item in account_result.get("candidates", []):
                    if isinstance(item, dict):
                        items.append({**item, "collected_account_id": account_id})
            counts = await import_analysis_items(
                session,
                run,
                items,
                {"source": "selenium_cdp", "account_ids": account_ids},
            )
            session.add(
                AuditLog(
                    actor_id=user_id,
                    action="analysis_run.collected_by_worker",
                    resource_type="analysis_run",
                    resource_id=run.id,
                    metadata_json={"imported": counts.imported, "skipped": counts.skipped, "account_ids": account_ids},
                )
            )
            await session.commit()
            return {
                "success": True,
                "run_id": run.id,
                "imported": counts.imported,
                "skipped": counts.skipped,
                "item_count": counts.item_count,
                "status": run.status,
            }
        except (SQLAlchemyError, TypeError, ValueError, RuntimeError, OSError) as exc:
            await session.rollback()
            failed = await session.get(AnalysisRun, run_id)
            if failed is not None:
                failed.status = AnalysisRunStatus.FAILED
                failed.error_message = str(exc)[:900]
                session.add(
                    AuditLog(
                        actor_id=user_id,
                        action="analysis_run.collection_failed",
                        resource_type="analysis_run",
                        resource_id=run_id,
                        metadata_json={"error_code": "COLLECTION_FAILED"},
                    )
                )
                await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "COLLECTION_FAILED", "message": str(exc)}


async def _persist_scheduled_timeline_collection(run_id: str) -> dict[str, Any]:
    """Collect a role timeline and persist its public metrics as one snapshot."""
    async with SessionLocal() as session:
        run = await session.get(AnalysisRun, run_id)
        if run is None:
            return {"success": False, "run_id": run_id, "error_code": "ANALYSIS_RUN_NOT_FOUND"}
        role = await session.scalar(select(ManagedRole).where(ManagedRole.account_id == run.account_id))
        account = await session.get(XAccount, run.account_id) if run.account_id else None
        config = await session.get(AnalyticsCollectionConfig, "default")
        if role is None or account is None or config is None:
            run.status = AnalysisRunStatus.FAILED
            run.error_message = "The configured role, account, or collection policy is unavailable"
            await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "COLLECTION_SCOPE_INVALID"}
        if int((run.raw_payload or {}).get("config_version", 0) or 0) != config.version:
            run.status = AnalysisRunStatus.FAILED
            run.error_message = "Collection configuration was updated before this run started"
            await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "COLLECTION_CONFIG_REPLACED"}
        handle = (role.x_account or account.username).strip().lstrip("@")
        if not handle:
            run.status = AnalysisRunStatus.FAILED
            run.error_message = "The role has no X account handle"
            await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "HANDLE_REQUIRED"}
        run.status = AnalysisRunStatus.IMPORTING
        run.started_at = datetime.now(UTC)
        await session.commit()
        try:
            result = collect_timeline(
                api_url=settings.bitbrowser_api_url,
                profile_id=role.profile_id,
                handle=handle,
                kind=run.kind,
                max_scrolls=config.max_scrolls,
                max_records=config.max_records,
            )
            if not result.get("success"):
                raise RuntimeError(str(result.get("error") or "Timeline collection failed"))
            counts = await import_analysis_items(
                session,
                run,
                list(result.get("records") or []),
                {
                    "source": "web_scheduled_timeline",
                    "scroll_count": int(result.get("scroll_count", 0) or 0),
                    "config_version": config.version,
                },
            )
            session.add(AuditLog(actor_id=run.requested_by, action="analytics_collection.completed", resource_type="analysis_run", resource_id=run.id, metadata_json={"kind": run.kind, "items": counts.item_count}))
            await session.commit()
            return {"success": True, "run_id": run.id, "item_count": counts.item_count}
        except (OSError, RuntimeError, ValueError, SQLAlchemyError) as exc:
            await session.rollback()
            failed = await session.get(AnalysisRun, run_id)
            if failed is not None:
                failed.status = AnalysisRunStatus.FAILED
                failed.error_message = str(exc)[:900]
                failed.finished_at = datetime.now(UTC)
                await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "TIMELINE_COLLECTION_FAILED", "message": str(exc)}


async def _persist_competitor_collection(run_id: str) -> dict[str, Any]:
    """Collect one configured competitor timeline through the bound role profile."""
    async with SessionLocal() as session:
        run = await session.get(AnalysisRun, run_id)
        if run is None:
            return {"success": False, "run_id": run_id, "error_code": "ANALYSIS_RUN_NOT_FOUND"}
        competitor_id = str((run.raw_payload or {}).get("competitor_id", ""))
        target = await session.get(CompetitorTarget, competitor_id) if competitor_id else None
        config = await session.scalar(
            select(CompetitorCollectionConfig).where(CompetitorCollectionConfig.competitor_id == competitor_id)
        ) if competitor_id else None
        role = await session.scalar(select(ManagedRole).where(ManagedRole.account_id == run.account_id))
        if target is None or config is None or role is None or not target.enabled:
            run.status = AnalysisRunStatus.FAILED
            run.error_message = "The configured competitor, role, or browser environment is unavailable"
            run.finished_at = datetime.now(UTC)
            await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "COMPETITOR_SCOPE_INVALID"}
        if int((run.raw_payload or {}).get("config_version", 0) or 0) != config.version:
            run.status = AnalysisRunStatus.FAILED
            run.error_message = "Competitor collection configuration was updated before this run started"
            run.finished_at = datetime.now(UTC)
            await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "COLLECTION_CONFIG_REPLACED"}
        run.status = AnalysisRunStatus.IMPORTING
        run.started_at = datetime.now(UTC)
        await session.commit()
        try:
            result = collect_timeline(
                api_url=settings.bitbrowser_api_url,
                profile_id=role.profile_id,
                handle=target.handle,
                kind="main_post",
                max_scrolls=config.max_scrolls,
                max_records=config.max_records,
            )
            if not result.get("success"):
                raise RuntimeError(str(result.get("error") or "Competitor timeline collection failed"))
            records = [
                {**item, "account_id": config.account_id}
                for item in list(result.get("records") or [])
                if isinstance(item, dict)
            ]
            counts = await import_analysis_items(
                session,
                run,
                records,
                {
                    "source": "web_competitor_timeline",
                    "scroll_count": int(result.get("scroll_count", 0) or 0),
                    "config_version": config.version,
                    "competitor_id": target.id,
                },
            )
            session.add(
                AuditLog(
                    actor_id=run.requested_by,
                    action="competitor_collection.completed",
                    resource_type="analysis_run",
                    resource_id=run.id,
                    metadata_json={"handle": target.handle, "items": counts.item_count},
                )
            )
            await session.commit()
            return {"success": True, "run_id": run.id, "item_count": counts.item_count}
        except (OSError, RuntimeError, ValueError, SQLAlchemyError) as exc:
            await session.rollback()
            failed = await session.get(AnalysisRun, run_id)
            if failed is not None:
                failed.status = AnalysisRunStatus.FAILED
                failed.error_message = str(exc)[:900]
                failed.finished_at = datetime.now(UTC)
                await session.commit()
            return {"success": False, "run_id": run_id, "error_code": "COMPETITOR_COLLECTION_FAILED", "message": str(exc)}


@celery_app.task(name="x_agent_ops.collect_analysis_run")
def collect_analysis_run(run_id: str, user_id: str, params: dict[str, Any]) -> dict[str, Any]:
    return asyncio.run(_persist_collected_analysis(run_id, user_id, params))


@celery_app.task(name="x_agent_ops.collect_scheduled_timeline")
def collect_scheduled_timeline(run_id: str) -> dict[str, Any]:
    return asyncio.run(_persist_scheduled_timeline_collection(run_id))


@celery_app.task(name="x_agent_ops.collect_competitor_timeline")
def collect_competitor_timeline(run_id: str) -> dict[str, Any]:
    return asyncio.run(_persist_competitor_collection(run_id))


@celery_app.task(name="x_agent_ops.import_analysis_run")
def import_analysis_run(
    run_id: str,
    user_id: str,
    items: list[dict[str, Any]],
    raw_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist pre-collected plugin output inside the Worker boundary."""
    return asyncio.run(_persist_analysis_import(run_id, user_id, items, raw_payload))


async def _dispatch_due_tasks() -> int:
    queued_count = 0
    async with SessionLocal() as session:
        result = await session.scalars(
            select(Task).where(
                Task.status.in_(TASK_DISPATCHABLE_STATUSES),
                Task.scheduled_at.is_not(None),
                Task.scheduled_at <= datetime.now(UTC),
            )
        )
        for task in result.all():
            approved_for_worker = await task_has_approved_review(session, task)
            if not approved_for_worker:
                continue
            try:
                queued = execute_tool.delay(
                    task.type,
                    task.params,
                    {
                        "request_id": task.id,
                        "task_id": task.id,
                        "user_id": task.created_by,
                        "account_id": task.target_accounts[0] if task.target_accounts else None,
                        "account_ids": task.target_accounts,
                        "dry_run": task.dry_run,
                        "approved": approved_for_worker,
                        "allow_external_execution": settings.allow_existing_tool_execution,
                    },
                )
            except (OperationalError, RedisError, OSError) as exc:
                logger.warning("Could not queue due task %s: %s", task.id, exc)
                continue
            transition_task(task, TaskStatus.QUEUED, reason="template dispatch")
            task.params = {**(task.params or {}), "celery_task_id": queued.id}
            queued_count += 1
        queued_count += await _dispatch_due_templates(session)
        await session.commit()
    return queued_count


def _advance_template(
    schedule_type: str, config: dict[str, Any], current: datetime, timezone_name: str = ""
) -> datetime | None:
    from app.services.task_scheduling import advance_schedule

    return advance_schedule(schedule_type, config, current, timezone_name)


async def _dispatch_due_templates(session) -> int:
    """Materialize due templates into normal Task rows and queue dry-run work."""
    try:
        dispatch_lock = try_acquire_distributed_lock("template_dispatch", ttl_seconds=60)
    except AccountLockError as exc:
        logger.warning("Template dispatch skipped because its lock is unavailable: %s", exc)
        return 0
    if dispatch_lock is None:
        logger.info("Template dispatch skipped because another scheduler owns the lock")
        return 0
    created_count = 0
    try:
        now = datetime.now(UTC)
        result = await session.scalars(
            select(TaskTemplate).where(
                TaskTemplate.enabled.is_(True),
                TaskTemplate.next_run_at.is_not(None),
                TaskTemplate.next_run_at <= now,
            )
        )
        for template in result.all():
            due_at = template.next_run_at
            if due_at is None:
                continue
            if due_at.tzinfo is None:
                due_at = due_at.replace(tzinfo=UTC)
            idempotency_key = f"template:{template.id}:{due_at.isoformat()}"
            existing = await session.scalar(select(Task).where(Task.idempotency_key == idempotency_key))
            previous_last_run = template.last_run_at
            next_run = _advance_template(
                template.schedule_type, template.schedule_config or {}, due_at, template.schedule_timezone
            )
            template.last_run_at = due_at
            template.next_run_at = next_run
            if next_run is None:
                template.enabled = False
            if existing is not None:
                continue
            conflict = await find_template_task_conflict(session, template)
            if conflict is not None:
                session.add(
                    AuditLog(
                        actor_id=template.created_by,
                        action="task_template.dispatch_skipped",
                        resource_type="task_template",
                        resource_id=template.id,
                        metadata_json={
                            "reason": conflict.reason,
                            "active_task_id": conflict.task.id,
                            "scheduled_at": due_at.isoformat(),
                        },
                    )
                )
                continue
            task = Task(
                type=template.type,
                status=(
                    TaskStatus.PENDING_APPROVAL
                    if task_requires_approval(template.type, dry_run=template.dry_run)
                    else TaskStatus.PENDING
                ),
                created_by=template.created_by,
                target_accounts=list(template.target_accounts or []),
                params={**(template.params or {}), "template_id": template.id, "template_run_at": due_at.isoformat()},
                dry_run=template.dry_run,
                idempotency_key=idempotency_key,
                scheduled_at=due_at,
            )
            session.add(task)
            await session.flush()
            if task.status == TaskStatus.PENDING_APPROVAL:
                session.add(ApprovalRequest(task_id=task.id))
                session.add(
                    AuditLog(
                        actor_id=template.created_by,
                        action="task_template.materialized",
                        resource_type="task",
                        resource_id=task.id,
                        metadata_json={"template_id": template.id, "schedule_type": template.schedule_type, "awaiting_approval": True},
                    )
                )
                created_count += 1
                continue
            try:
                queued = execute_tool.delay(task.type, task.params, {"request_id": task.id, "task_id": task.id, "user_id": task.created_by, "account_id": task.target_accounts[0] if task.target_accounts else None, "account_ids": task.target_accounts, "dry_run": task.dry_run, "approved": True, "allow_external_execution": settings.allow_existing_tool_execution})
            except (OperationalError, RedisError, OSError) as exc:
                logger.warning("Could not queue template task %s: %s", task.id, exc)
                await session.delete(task)
                await session.flush()
                template.last_run_at = previous_last_run
                template.next_run_at = due_at
                if next_run is None:
                    template.enabled = True
                continue
            transition_task(task, TaskStatus.QUEUED, reason="template dispatch")
            task.params = {**task.params, "celery_task_id": queued.id}
            session.add(
                TaskExecutionEvent(
                    task_id=task.id,
                    event_type="task.queued",
                    status=TaskStatus.QUEUED,
                    message="周期模板已实例化并投递到 Celery 队列。",
                    payload_json={"template_id": template.id, "celery_task_id": queued.id},
                )
            )
            session.add(
                AuditLog(
                    actor_id=template.created_by,
                    action="task_template.materialized",
                    resource_type="task",
                    resource_id=task.id,
                    metadata_json={"template_id": template.id, "schedule_type": template.schedule_type},
                )
            )
            created_count += 1
        return created_count
    finally:
        release_distributed_lock(dispatch_lock)


@celery_app.task(name="x_agent_ops.dispatch_due_tasks")
def dispatch_due_tasks() -> None:
    """Compatibility entry point; delegate to the API-lifecycle coordinator.

    Older Beat schedules may still publish this task. Keeping the name avoids
    an abrupt deployment break, while the canonical coordinator owns leases,
    recovery and template materialization now.
    """
    logger.warning("x_agent_ops.dispatch_due_tasks is deprecated; using SchedulerCoordinator")
    from app.services.scheduler import SchedulerCoordinator

    asyncio.run(SchedulerCoordinator().dispatch_due())
