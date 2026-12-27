from fastapi import APIRouter, Depends, HTTPException, status
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.permissions import ensure_account_access, require_roles, user_role_names
from app.deps import current_user, db_session
from app.models import AuditLog, BrowserProfile, User, XAccount
from app.schemas import (
    EmergencyStopRead,
    EmergencyStopUpdate,
    ModelConfigurationRead,
    ModelConfigurationUpdate,
    ModelHealthRead,
    SystemCapabilitiesRead,
    ToolPreflightRead,
)
from app.services.controls import get_emergency_stop, set_emergency_stop
from app.services.model_config import public_model_configuration, save_model_configuration
from app.services.model_health import model_health
from app.services.preflight import run_preflight

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/capabilities", response_model=SystemCapabilitiesRead)
async def system_capabilities(user: User = Depends(current_user)) -> SystemCapabilitiesRead:
    """Expose rollout switches so clients do not present unavailable controls."""
    _ = user
    return SystemCapabilitiesRead(
        agent_actions_enabled=settings.agent_actions_enabled,
        agent_write_tools_enabled=settings.agent_allow_write_tools,
        agent_require_approval_for_write=settings.agent_require_approval_for_write,
        browser_environment_preparation_enabled=settings.agent_actions_prepare_environment,
        global_dry_run=settings.global_dry_run,
        global_write_enabled=settings.global_write_enabled,
    )


@router.get("/tool-preflight", response_model=ToolPreflightRead)
async def tool_preflight(
    account_id: str | None = None,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager", "operator", "reviewer")),
) -> dict:
    source_account_id = None
    profile_id = None
    controlled_profile = None
    if account_id:
        await ensure_account_access(session, user, [account_id])
        account = await session.get(XAccount, account_id)
        if account is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
        metadata = account.metadata_json or {}
        source_account_id = str(metadata.get("source_account_id", "")).strip() or None
        controlled_profile = await session.scalar(
            select(BrowserProfile).where(BrowserProfile.account_id == account.id)
        )
        profile_id = (
            controlled_profile.profile_id
            if controlled_profile is not None
            else str(metadata.get("profile_id", "")).strip() or None
        )
    result = run_preflight(account_source_id=source_account_id, profile_id=profile_id)
    if account_id:
        web_account_ready = account.status == "active"
        result["checks"].append(
            {
                "name": "web_account_status",
                "ok": web_account_ready,
                "detail": "Web account is enabled" if web_account_ready else "Web account is paused or disabled",
            }
        )
        profile_ready = controlled_profile is not None and controlled_profile.status == "active"
        result["checks"].append(
            {
                "name": "controlled_browser_profile",
                "ok": profile_ready,
                "detail": (
                    "Bound browser profile is active"
                    if profile_ready
                    else "No active browser profile is bound to the account"
                ),
            }
        )
        result["dry_run_ready"] = bool(result["dry_run_ready"] and web_account_ready and profile_ready)
        result["live_ready"] = bool(result["live_ready"] and web_account_ready and profile_ready)
    return result


@router.get("/model-health", response_model=ModelHealthRead)
async def model_health_status(
    probe: bool = False,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> dict:
    if probe and not (await user_role_names(session, user)).intersection({"admin", "ops_manager"}):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator permission required")
    return model_health(probe=probe)


@router.get("/model-config", response_model=ModelConfigurationRead)
async def model_configuration_status(
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> dict:
    _ = user
    return public_model_configuration()


@router.put("/model-config", response_model=ModelConfigurationRead)
async def update_model_configuration(
    payload: ModelConfigurationUpdate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> dict:
    values = payload.model_dump(exclude={"api_key"})
    values["api_key"] = payload.api_key.get_secret_value() if payload.api_key else None
    try:
        result = save_model_configuration(values)
    except (OSError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    session.add(
        AuditLog(
            actor_id=user.id,
            action="system.model_configuration_updated",
            resource_type="model_configuration",
            metadata_json={
                "provider": result["provider"],
                "model": result["model"],
                "api_key_configured": result["api_key_configured"],
            },
        )
    )
    await session.commit()
    return result


@router.get("/emergency-stop", response_model=EmergencyStopRead)
async def emergency_stop_status(user: User = Depends(current_user)) -> EmergencyStopRead:
    enabled, source = get_emergency_stop()
    _ = user
    return EmergencyStopRead(enabled=enabled, source=source)


@router.put("/emergency-stop", response_model=EmergencyStopRead)
async def update_emergency_stop(
    payload: EmergencyStopUpdate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin")),
) -> EmergencyStopRead:
    try:
        set_emergency_stop(payload.enabled)
    except (RedisError, OSError) as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Redis control unavailable") from exc
    session.add(
        AuditLog(
            actor_id=user.id,
            action="system.emergency_stop_enabled" if payload.enabled else "system.emergency_stop_disabled",
            resource_type="system_control",
            metadata_json={"enabled": payload.enabled},
        )
    )
    await session.commit()
    return EmergencyStopRead(enabled=payload.enabled, source="redis")
