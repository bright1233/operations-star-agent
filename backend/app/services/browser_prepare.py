"""Unified browser environment preflight for the Action Agent and operators.

Preparing a BitBrowser Profile only starts an isolated browser window: it never
publishes, replies, or likes. Every attempt, failure, and retry is recorded in
``browser_profile_events`` and the audit log so the UI can prove that no
outbound action happened during preparation.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.permissions import accessible_account_ids
from app.models import AuditLog, BrowserProfile, BrowserProfileEvent, ManagedRole, User
from app.services.bitbrowser import (
    BitBrowserError,
    check_api_available,
    check_cdp_ready,
    find_remote_profile,
    open_profile,
)
from app.services.locks import (
    AccountLockError,
    release_distributed_lock,
    try_acquire_distributed_lock,
)

logger = logging.getLogger(__name__)
_LOCAL_PROFILE_LOCKS: dict[str, asyncio.Lock] = {}

ROLE_NOT_FOUND = "ROLE_NOT_FOUND"
ROLE_AMBIGUOUS = "ROLE_AMBIGUOUS"
ACCOUNT_SCOPE_DENIED = "ACCOUNT_SCOPE_DENIED"
PROFILE_NOT_BOUND = "PROFILE_NOT_BOUND"
BITBROWSER_UNREACHABLE = "BITBROWSER_UNREACHABLE"
PROFILE_NOT_FOUND = "PROFILE_NOT_FOUND"
PROFILE_OPEN_FAILED = "PROFILE_OPEN_FAILED"
CDP_NOT_READY = "CDP_NOT_READY"
PROFILE_BUSY = "PROFILE_BUSY"

ERROR_MESSAGES = {
    ROLE_NOT_FOUND: "未找到指定的运营角色。",
    ROLE_AMBIGUOUS: "角色名称匹配到多个角色，请明确指定。",
    ACCOUNT_SCOPE_DENIED: "当前用户无权访问该角色绑定的账号。",
    PROFILE_NOT_BOUND: "该角色尚未绑定 X 账号或浏览器 Profile。",
    BITBROWSER_UNREACHABLE: "BitBrowser 本地 API 不可用。",
    PROFILE_NOT_FOUND: "BitBrowser 中不存在该 Profile。",
    PROFILE_OPEN_FAILED: "BitBrowser Profile 启动失败。",
    CDP_NOT_READY: "重试后仍未检测到 CDP WebSocket 地址。",
    PROFILE_BUSY: "该 Profile 正在被其他操作占用。",
}


class BrowserPrepareResult(BaseModel):
    """Structured outcome returned to the API; never contains secrets."""

    ready: bool = False
    role_id: str = ""
    account_id: str = ""
    profile_id: str = ""
    browser_profile_id: str = ""
    attempts: int = 0
    cdp_ready: bool = False
    opened: bool = False
    error_code: str = ""
    message: str = ""


class _PrepareFailure(Exception):
    def __init__(self, error_code: str, message: str = "") -> None:
        super().__init__(message or ERROR_MESSAGES.get(error_code, error_code))
        self.error_code = error_code
        self.message = message or ERROR_MESSAGES.get(error_code, error_code)


async def _log_event(
    session: AsyncSession,
    profile_row_id: str,
    event_type: str,
    status_value: str,
    message: str,
    user_id: str,
) -> None:
    session.add(
        BrowserProfileEvent(
            profile_id=profile_row_id,
            event_type=event_type,
            status=status_value,
            message=message[:1000],
            created_by=user_id,
        )
    )


async def _resolve_role_binding(session: AsyncSession, role_id: str) -> tuple[ManagedRole, BrowserProfile]:
    role = await session.scalar(
        select(ManagedRole).where((ManagedRole.id == role_id) | (ManagedRole.role_id == role_id))
    )
    if role is None:
        raise _PrepareFailure(ROLE_NOT_FOUND)
    if not role.account_id:
        raise _PrepareFailure(PROFILE_NOT_BOUND)
    profile = await session.scalar(
        select(BrowserProfile).where(
            BrowserProfile.provider == "bitbrowser", BrowserProfile.account_id == role.account_id
        )
    )
    if profile is None:
        raise _PrepareFailure(PROFILE_NOT_BOUND)
    return role, profile


async def prepare_role_environment(
    session: AsyncSession,
    *,
    role_id: str,
    user: User,
    max_attempts: int | None = None,
) -> BrowserPrepareResult:
    """Open the role's BitBrowser Profile and verify CDP readiness with retries.

    The call only prepares the environment; it never executes publish or reply
    tools. All state changes are persisted as profile events and audit logs.
    """
    attempts_limit = max(1, int(max_attempts or settings.browser_prepare_max_attempts))
    base_result = BrowserPrepareResult(role_id=str(role_id))

    # Resolve role -> account -> profile and enforce account scope first.
    try:
        role, profile = await _resolve_role_binding(session, str(role_id))
    except _PrepareFailure as exc:
        return base_result.model_copy(update={"error_code": exc.error_code, "message": exc.message})

    allowed_accounts = await accessible_account_ids(session, user)
    if role.account_id not in allowed_accounts:
        session.add(
            AuditLog(
                actor_id=user.id,
                action="browser_environment.prepare_denied",
                resource_type="managed_role",
                resource_id=role.id,
                metadata_json={"error_code": ACCOUNT_SCOPE_DENIED},
            )
        )
        return base_result.model_copy(
            update={
                "role_id": role.id,
                "account_id": str(role.account_id or ""),
                "error_code": ACCOUNT_SCOPE_DENIED,
                "message": ERROR_MESSAGES[ACCOUNT_SCOPE_DENIED],
            }
        )

    result = base_result.model_copy(
        update={
            "role_id": role.id,
            "account_id": str(role.account_id or ""),
            "profile_id": profile.profile_id,
            "browser_profile_id": profile.id,
        }
    )

    # Serialize concurrent preparations for the same profile.  A missing
    # distributed lock is unsafe for a browser runtime, so preparation fails
    # closed instead of starting a second session against the same Profile.
    lock = None
    local_lock: asyncio.Lock | None = None
    try:
        lock = try_acquire_distributed_lock(f"browser_prepare:{profile.profile_id}", ttl_seconds=120)
    except AccountLockError:
        if settings.app_env.lower() == "production":
            await _log_event(session, profile.id, "prepare", "error", "无法获取浏览器环境锁，已拒绝继续启动。", user.id)
            return result.model_copy(
                update={"error_code": PROFILE_BUSY, "message": "浏览器环境锁不可用，为避免并发占用已拒绝启动。"}
            )
        # Development can run without Redis.  A process-local fallback still
        # prevents two coroutines from preparing the same Profile at once.
        local_lock = _LOCAL_PROFILE_LOCKS.setdefault(str(profile.profile_id), asyncio.Lock())
        if local_lock.locked():
            return result.model_copy(update={"error_code": PROFILE_BUSY, "message": ERROR_MESSAGES[PROFILE_BUSY]})
        await local_lock.acquire()
    if lock is None and local_lock is None:
        await _log_event(session, profile.id, "prepare", "warning", ERROR_MESSAGES[PROFILE_BUSY], user.id)
        return result.model_copy(update={"error_code": PROFILE_BUSY, "message": ERROR_MESSAGES[PROFILE_BUSY]})

    try:
        if not await check_api_available():
            await _log_event(session, profile.id, "prepare", "error", ERROR_MESSAGES[BITBROWSER_UNREACHABLE], user.id)
            return result.model_copy(
                update={"error_code": BITBROWSER_UNREACHABLE, "message": ERROR_MESSAGES[BITBROWSER_UNREACHABLE]}
            )

        try:
            remote = await find_remote_profile(profile.profile_id)
        except BitBrowserError as exc:
            message = f"{ERROR_MESSAGES[BITBROWSER_UNREACHABLE]} {str(exc)[:700]}"
            await _log_event(session, profile.id, "prepare", "error", message, user.id)
            return result.model_copy(update={"error_code": BITBROWSER_UNREACHABLE, "message": message})
        if remote is None:
            await _log_event(session, profile.id, "prepare", "error", ERROR_MESSAGES[PROFILE_NOT_FOUND], user.id)
            return result.model_copy(
                update={"error_code": PROFILE_NOT_FOUND, "message": ERROR_MESSAGES[PROFILE_NOT_FOUND]}
            )

        attempts = 0
        last_message = ""
        opened = False
        while attempts < attempts_limit:
            attempts += 1
            candidate_endpoints: list[str] = []
            known = str(profile.cdp_endpoint or "").strip()
            if known:
                candidate_endpoints.append(known)
            remote_http = str(remote.get("http", remote.get("debugPort", "")) or "").strip()
            if remote_http:
                candidate_endpoints.append(f"http://{remote_http.lstrip('/')}")

            # If the browser is already open with a live CDP endpoint, reuse it.
            for endpoint in dict.fromkeys(candidate_endpoints):
                probe = await check_cdp_ready(endpoint)
                if probe.get("ready"):
                    profile.cdp_endpoint = endpoint
                    profile.status = "active"
                    profile.last_health_at = datetime.now(UTC)
                    profile.last_health_message = "BitBrowser Profile 已启动，CDP 已就绪。"
                    await _log_event(session, profile.id, "prepare", "active", profile.last_health_message, user.id)
                    return result.model_copy(
                        update={
                            "ready": True,
                            "attempts": attempts,
                            "cdp_ready": True,
                            "opened": opened,
                            "message": profile.last_health_message,
                        }
                    )

            try:
                cdp_endpoint = await open_profile(profile.profile_id)
                opened = True
            except BitBrowserError as exc:
                last_message = f"{ERROR_MESSAGES[PROFILE_OPEN_FAILED]} {exc}"[:1000]
                await _log_event(session, profile.id, "prepare", "error", last_message, user.id)
                continue

            profile.cdp_endpoint = cdp_endpoint
            await asyncio.sleep(max(0.0, settings.browser_prepare_open_wait_seconds))

            # Poll /json/version with exponential backoff (1s, 2s, 4s, ...).
            backoff = max(0.0, settings.browser_prepare_retry_base_seconds)
            probe: dict[str, Any] = {"ready": False}
            for _ in range(attempts_limit + 2):
                probe = await check_cdp_ready(cdp_endpoint)
                if probe.get("ready"):
                    break
                await asyncio.sleep(backoff)
                backoff *= 2
            if probe.get("ready"):
                profile.status = "active"
                profile.last_health_at = datetime.now(UTC)
                profile.last_health_message = "BitBrowser Profile 已启动，CDP 已就绪。"
                await _log_event(session, profile.id, "prepare", "active", profile.last_health_message, user.id)
                return result.model_copy(
                    update={
                        "ready": True,
                        "attempts": attempts,
                        "cdp_ready": True,
                        "opened": True,
                        "message": profile.last_health_message,
                    }
                )
            last_message = f"第 {attempts} 次尝试：{ERROR_MESSAGES[CDP_NOT_READY]}"
            await _log_event(session, profile.id, "prepare", "warning", last_message, user.id)

        profile.status = "error"
        profile.last_health_message = ERROR_MESSAGES[CDP_NOT_READY]
        session.add(
            AuditLog(
                actor_id=user.id,
                action="browser_environment.prepare_failed",
                resource_type="browser_profile",
                resource_id=profile.id,
                metadata_json={
                    "role_id": role.id,
                    "profile_id": profile.profile_id,
                    "attempts": attempts,
                    "error_code": CDP_NOT_READY,
                },
            )
        )
        return result.model_copy(
            update={
                "attempts": attempts,
                "opened": opened,
                "error_code": CDP_NOT_READY,
                "message": f"重试 {attempts} 次后仍未检测到 CDP WebSocket 地址。{last_message}".strip(),
            }
        )
    finally:
        if lock is not None:
            release_distributed_lock(lock)
        if local_lock is not None and local_lock.locked():
            local_lock.release()
