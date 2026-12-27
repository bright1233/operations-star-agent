from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.deps import current_user, db_session
from app.models import AuditLog, BrowserProfile, BrowserProfileEvent, ManagedRole, User
from app.services.bitbrowser import BitBrowserError, list_profiles, open_profile

router = APIRouter(prefix="/browser-environment", tags=["browser-environment"])


async def _refresh(session: AsyncSession) -> list[BrowserProfile]:
    remote = await list_profiles()
    roles = {role.profile_id: role for role in (await session.scalars(select(ManagedRole))).all()}
    now = datetime.now(UTC)
    output: list[BrowserProfile] = []
    for item in remote:
        profile_id = str(item.get("id", item.get("profileId", ""))).strip()
        if not profile_id:
            continue
        profile = await session.scalar(select(BrowserProfile).where(BrowserProfile.provider == "bitbrowser", BrowserProfile.profile_id == profile_id))
        role = roles.get(profile_id)
        if profile is None:
            profile = BrowserProfile(provider="bitbrowser", profile_id=profile_id)
            session.add(profile)
        profile.name = str(item.get("name", item.get("remark", profile_id))).strip() or profile_id
        profile.api_base_url = settings.bitbrowser_api_url
        profile.cdp_endpoint = str(item.get("http", item.get("debugPort", ""))).strip() or None
        profile.account_id = role.account_id if role else None
        is_open = str(item.get("status", "")) == "1"
        profile.status = "active" if is_open else "paused"
        profile.last_health_at = now
        profile.last_health_message = "BitBrowser Profile 已发现"
        profile.metadata_json = {"remote": item, "managed_role_id": role.id if role else None}
        output.append(profile)
    await session.flush()
    return output


@router.get("")
async def get_environment(session: AsyncSession = Depends(db_session), _: User = Depends(current_user)) -> list[dict]:
    profiles = list((await session.scalars(select(BrowserProfile).where(BrowserProfile.provider == "bitbrowser").order_by(BrowserProfile.name))).all())
    return [{"id": item.id, "profileId": item.profile_id, "name": item.name, "status": item.status, "accountId": item.account_id, "lastHealthAt": item.last_health_at, "message": item.last_health_message} for item in profiles]


@router.post("/refresh")
async def refresh_environment(session: AsyncSession = Depends(db_session), _: User = Depends(current_user)) -> list[dict]:
    try:
        profiles = await _refresh(session)
        await session.commit()
    except BitBrowserError as exc:
        await session.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return [{"id": item.id, "profileId": item.profile_id, "name": item.name, "status": item.status, "accountId": item.account_id, "lastHealthAt": item.last_health_at, "message": item.last_health_message} for item in profiles]


@router.post("/{browser_profile_id}/open")
async def open_environment_profile(
    browser_profile_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> dict:
    profile = await session.get(BrowserProfile, browser_profile_id)
    if profile is None or profile.provider != "bitbrowser":
        raise HTTPException(status_code=404, detail="BitBrowser Profile 不存在。")
    try:
        cdp_endpoint = await open_profile(profile.profile_id)
    except BitBrowserError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    checked_at = datetime.now(UTC)
    profile.cdp_endpoint = cdp_endpoint
    profile.status = "active"
    profile.last_health_at = checked_at
    profile.last_health_message = "BitBrowser Profile 已启动，CDP 已就绪。"
    session.add(BrowserProfileEvent(profile_id=profile.id, event_type="profile_opened", status="active", message=profile.last_health_message, created_by=user.id))
    session.add(AuditLog(actor_id=user.id, action="browser_profile.opened", resource_type="browser_profile", resource_id=profile.id, metadata_json={"profile_id": profile.profile_id, "cdp_endpoint": cdp_endpoint}))
    await session.commit()
    return {"id": profile.id, "profileId": profile.profile_id, "cdpEndpoint": cdp_endpoint, "status": profile.status, "message": profile.last_health_message}
