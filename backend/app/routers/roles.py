from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.permissions import require_admin
from app.deps import current_user, db_session
from app.models import ContentItem, ManagedRole, RoleMediaAsset, User
from app.schemas import (
    ManagedRoleCreate,
    ManagedRoleRead,
    RoleLookupCandidate,
    RoleLookupRead,
    RoleLookupRequest,
    RoleMediaRead,
)
from app.services.browser_prepare import prepare_role_environment
from app.services.qwen import QwenError, generate_post_copy
from app.services.role_platform import RolePlatformClient, RolePlatformError, RoleSyncService

router = APIRouter(prefix="/roles", tags=["roles"])


def _error(exc: RolePlatformError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.post("/lookup", response_model=RoleLookupRead)
async def lookup_role(payload: RoleLookupRequest, _: User = Depends(current_user)) -> RoleLookupRead:
    try:
        items = await RolePlatformClient().find(payload.query)
    except RolePlatformError as exc:
        raise _error(exc) from exc
    return RoleLookupRead(candidates=[RoleLookupCandidate(role_id=str(item.get("role_id", item.get("id", ""))), name=str(item.get("name", ""))) for item in items])


@router.get("", response_model=list[ManagedRoleRead])
async def list_roles(session: AsyncSession = Depends(db_session), _: User = Depends(current_user)) -> list[ManagedRole]:
    return list((await session.scalars(select(ManagedRole).order_by(ManagedRole.created_at.desc()))).all())


@router.post("/{role_id}/environment/prepare")
async def prepare_role_environment_endpoint(
    role_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> dict:
    """Start the role's BitBrowser Profile and verify CDP readiness.

    Environment preparation only opens the browser window; it never executes
    a publish or reply action. All outcomes are audited.
    """
    result = await prepare_role_environment(session, role_id=role_id, user=user)
    await session.commit()
    return result.model_dump()


@router.post("", response_model=ManagedRoleRead, status_code=status.HTTP_201_CREATED)
async def create_role(payload: ManagedRoleCreate, session: AsyncSession = Depends(db_session), _: User = Depends(require_admin())) -> ManagedRole:
    try:
        role = await RoleSyncService(session).create_from_role_id(payload.role_id.strip())
        await session.commit()
        await session.refresh(role)
        return role
    except RolePlatformError as exc:
        await session.rollback()
        raise _error(exc) from exc


@router.post("/{role_id}/catalog", response_model=list[RoleMediaRead])
async def refresh_catalog(role_id: str, session: AsyncSession = Depends(db_session), _: User = Depends(require_admin())) -> list[RoleMediaAsset]:
    role = await session.get(ManagedRole, role_id)
    if role is None:
        raise HTTPException(status_code=404, detail="Role not found")
    try:
        assets = await RoleSyncService(session).catalog(role)
        await session.commit()
        return assets
    except RolePlatformError as exc:
        await session.rollback()
        raise _error(exc) from exc


@router.post("/{role_id}/media/sync")
async def sync_media(role_id: str, session: AsyncSession = Depends(db_session), _: User = Depends(require_admin())) -> dict[str, int]:
    role = await session.get(ManagedRole, role_id)
    if role is None:
        raise HTTPException(status_code=404, detail="Role not found")
    try:
        result = await RoleSyncService(session).download(role)
        await session.commit()
        return result
    except RolePlatformError as exc:
        await session.rollback()
        raise _error(exc) from exc


@router.get("/{role_id}/media", response_model=list[RoleMediaRead])
async def list_media(role_id: str, session: AsyncSession = Depends(db_session), _: User = Depends(current_user)) -> list[RoleMediaAsset]:
    return list((await session.scalars(select(RoleMediaAsset).where(RoleMediaAsset.role_id == role_id).order_by(RoleMediaAsset.created_at.desc()))).all())


@router.post("/{role_id}/generate-post-copy")
async def generate_role_post_copy(role_id: str, session: AsyncSession = Depends(db_session), user: User = Depends(current_user)) -> dict:
    role = await session.get(ManagedRole, role_id)
    if role is None or not role.account_id:
        raise HTTPException(status_code=404, detail="Role not found")
    asset = await session.scalar(select(RoleMediaAsset).where(RoleMediaAsset.role_id == role.id, RoleMediaAsset.source_type == "video", RoleMediaAsset.available.is_(True), RoleMediaAsset.used.is_(False)).order_by(RoleMediaAsset.synced_at, RoleMediaAsset.id))
    if asset is None:
        raise HTTPException(status_code=409, detail="没有可用且未使用的视频素材")
    history = list((await session.scalars(select(ContentItem.body).where(ContentItem.account_id == role.account_id).order_by(ContentItem.created_at.desc()).limit(12))).all())
    try:
        copy = await generate_post_copy(role_name=role.name, persona=role.persona, language=role.language, description=asset.description, prompt_summary=asset.prompt_summary, history=history)
    except QwenError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    media_root = Path(settings.media_root).resolve()
    local_path = Path(asset.local_path).resolve()
    try:
        media_ref = local_path.relative_to(media_root).as_posix()
    except ValueError:
        raise HTTPException(status_code=409, detail="素材文件不在本系统媒体目录中")
    content = ContentItem(account_id=role.account_id, created_by=user.id, body=copy, media_refs=[media_ref], source="qwen", metadata_json={"managed_role_id": role.id, "media_asset_id": asset.id, "source_description": asset.description})
    session.add(content)
    await session.commit()
    await session.refresh(content)
    return {"contentId": content.id, "copy": copy, "mediaAssetId": asset.id, "mediaName": asset.filename}


@router.get("/media/{asset_id}/preview")
async def preview_media(asset_id: str, session: AsyncSession = Depends(db_session), _: User = Depends(current_user)) -> FileResponse:
    asset = await session.get(RoleMediaAsset, asset_id)
    if asset is None or not asset.available:
        raise HTTPException(status_code=404, detail="Media not available")
    path = Path(asset.local_path).resolve()
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Media file not found")
    return FileResponse(path, filename=asset.filename or path.name)
