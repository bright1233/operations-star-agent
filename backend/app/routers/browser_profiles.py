"""Controlled browser runtime configuration and health checks."""

from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.permissions import accessible_account_ids, has_full_account_scope, require_roles
from app.deps import current_user, db_session
from app.models import AuditLog, BrowserProfile, BrowserProfileEvent, User, XAccount
from app.schemas import (
    BrowserProfileBindRequest,
    BrowserProfileCreate,
    BrowserProfileHealthRead,
    BrowserProfileRead,
    BrowserProfileUpdate,
)

router = APIRouter(prefix="/browser-profiles", tags=["browser-profiles"])

def _validate_endpoint(value: str | None, field_name: str) -> str | None:
    if value is None or not value.strip():
        return None
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{field_name} must be an http(s) URL without credentials",
        )
    return value.strip().rstrip("/")


async def _get_visible_profile(
    profile_id: str, session: AsyncSession, user: User
) -> BrowserProfile:
    profile = await session.get(BrowserProfile, profile_id)
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Browser profile not found")
    if profile.account_id:
        allowed = await accessible_account_ids(session, user)
        if not await has_full_account_scope(session, user) and profile.account_id not in allowed:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Browser profile not found")
    elif not await has_full_account_scope(session, user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Browser profile not found")
    return profile


async def _write_audit(session: AsyncSession, user: User, action: str, profile_id: str, metadata: dict | None = None) -> None:
    session.add(
        AuditLog(
            actor_id=user.id,
            action=action,
            resource_type="browser_profile",
            resource_id=profile_id,
            metadata_json=metadata or {},
        )
    )


@router.get("", response_model=list[BrowserProfileRead])
async def list_browser_profiles(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[BrowserProfile]:
    profiles = list((await session.scalars(select(BrowserProfile).order_by(BrowserProfile.created_at.desc()))).all())
    if await has_full_account_scope(session, user):
        return profiles
    allowed = await accessible_account_ids(session, user)
    return [profile for profile in profiles if profile.account_id and profile.account_id in allowed]


@router.post("", response_model=BrowserProfileRead, status_code=status.HTTP_201_CREATED)
async def create_browser_profile(
    payload: BrowserProfileCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> BrowserProfile:
    api_base_url = _validate_endpoint(payload.api_base_url, "api_base_url")
    cdp_endpoint = _validate_endpoint(payload.cdp_endpoint, "cdp_endpoint")
    profile = BrowserProfile(
        provider=payload.provider,
        name=payload.name.strip(),
        profile_id=payload.profile_id.strip(),
        cdp_endpoint=cdp_endpoint,
        api_base_url=api_base_url or (settings.bitbrowser_api_url if payload.provider == "bitbrowser" else None),
        runtime_dir_ref=payload.runtime_dir_ref,
        proxy_ref=payload.proxy_ref,
        max_concurrency=min(payload.max_concurrency, settings.browser_max_concurrency),
        lock_ttl_seconds=payload.lock_ttl_seconds,
        tool_version=payload.tool_version.strip(),
        created_by=user.id,
    )
    session.add(profile)
    try:
        await session.flush()
        await _write_audit(session, user, "browser_profile.created", profile.id)
        await session.commit()
        await session.refresh(profile)
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Provider and profile_id already exist") from exc
    return profile


@router.get("/{profile_id}", response_model=BrowserProfileRead)
async def get_browser_profile(
    profile_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> BrowserProfile:
    return await _get_visible_profile(profile_id, session, user)


@router.patch("/{profile_id}", response_model=BrowserProfileRead)
async def update_browser_profile(
    profile_id: str,
    payload: BrowserProfileUpdate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> BrowserProfile:
    profile = await session.get(BrowserProfile, profile_id)
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Browser profile not found")
    updates = payload.model_dump(exclude_unset=True)
    if "api_base_url" in updates:
        updates["api_base_url"] = _validate_endpoint(updates["api_base_url"], "api_base_url")
    if "cdp_endpoint" in updates:
        updates["cdp_endpoint"] = _validate_endpoint(updates["cdp_endpoint"], "cdp_endpoint")
    for key in ("name", "profile_id", "tool_version"):
        if key in updates and isinstance(updates[key], str):
            updates[key] = updates[key].strip()
    if "max_concurrency" in updates:
        updates["max_concurrency"] = min(updates["max_concurrency"], settings.browser_max_concurrency)
    for key, value in updates.items():
        setattr(profile, key, value)
    try:
        await session.flush()
        await _write_audit(session, user, "browser_profile.updated", profile.id, {"fields": sorted(updates)})
        await session.commit()
        await session.refresh(profile)
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Provider and profile_id already exist") from exc
    return profile


@router.post("/{profile_id}/bind-account", response_model=BrowserProfileRead)
async def bind_browser_profile(
    profile_id: str,
    payload: BrowserProfileBindRequest,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> BrowserProfile:
    profile = await session.get(BrowserProfile, profile_id)
    account = await session.get(XAccount, payload.account_id)
    if profile is None or account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Browser profile or account not found")
    existing = await session.scalar(select(BrowserProfile).where(BrowserProfile.account_id == account.id))
    if existing is not None and existing.id != profile.id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Account is already bound to another browser profile")
    profile.account_id = account.id
    await _write_audit(session, user, "browser_profile.bound", profile.id, {"account_id": account.id})
    await session.commit()
    await session.refresh(profile)
    return profile


@router.post("/{profile_id}/unbind-account", response_model=BrowserProfileRead)
async def unbind_browser_profile(
    profile_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> BrowserProfile:
    profile = await session.get(BrowserProfile, profile_id)
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Browser profile not found")
    old_account_id = profile.account_id
    profile.account_id = None
    await _write_audit(session, user, "browser_profile.unbound", profile.id, {"account_id": old_account_id})
    await session.commit()
    await session.refresh(profile)
    return profile


@router.post("/{profile_id}/health", response_model=BrowserProfileHealthRead)
async def check_browser_profile_health(
    profile_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> BrowserProfileHealthRead:
    profile = await _get_visible_profile(profile_id, session, user)
    checked_at = datetime.now(UTC)
    endpoint = profile.api_base_url or profile.cdp_endpoint
    reachable: bool | None = None
    message = "No health endpoint configured"
    next_status = profile.status
    if endpoint:
        try:
            path = "/json/version" if profile.provider == "edge_cdp" else "/health"
            async with httpx.AsyncClient(timeout=settings.browser_health_timeout_seconds, follow_redirects=False) as client:
                if profile.provider == "edge_cdp":
                    response = await client.get(f"{endpoint.rstrip('/')}{path}")
                else:
                    response = await client.post(f"{endpoint.rstrip('/')}{path}", content=b"")
            reachable = response.is_success
            if response.status_code in {401, 403}:
                next_status = "auth_expired"
                message = "Browser endpoint requires authentication"
            elif reachable:
                next_status = profile.status if profile.status in {"paused", "disabled"} else "active"
                message = "Browser endpoint reachable"
            else:
                next_status = "unhealthy"
                message = f"Browser endpoint returned HTTP {response.status_code}"
        except (httpx.HTTPError, OSError) as exc:
            reachable = False
            next_status = "unhealthy"
            message = f"Browser endpoint unavailable: {exc}"
    profile.status = next_status
    profile.last_health_at = checked_at
    profile.last_health_message = message[:500]
    session.add(
        BrowserProfileEvent(
            profile_id=profile.id,
            event_type="health_check",
            status=next_status,
            message=message[:1000],
            created_by=user.id,
        )
    )
    await _write_audit(session, user, "browser_profile.health_checked", profile.id, {"reachable": reachable})
    await session.commit()
    return BrowserProfileHealthRead(
        profile_id=profile.id,
        status=profile.status,
        reachable=reachable,
        message=message,
        checked_at=checked_at,
    )


@router.get("/{profile_id}/events", response_model=list[dict])
async def list_browser_profile_events(
    profile_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> list[dict]:
    await _get_visible_profile(profile_id, session, user)
    events = list(
        (
            await session.scalars(
                select(BrowserProfileEvent)
                .where(BrowserProfileEvent.profile_id == profile_id)
                .order_by(BrowserProfileEvent.created_at.desc())
                .limit(100)
            )
        ).all()
    )
    return [
        {
            "id": event.id,
            "profile_id": event.profile_id,
            "event_type": event.event_type,
            "status": event.status,
            "message": event.message,
            "created_by": event.created_by,
            "created_at": event.created_at,
        }
        for event in events
    ]
