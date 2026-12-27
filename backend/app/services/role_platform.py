"""External role-platform synchronization for the independent operations system."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import ManagedRole, RoleMediaAsset, XAccount
from app.services.role_region import normalize_role_region


class RolePlatformError(RuntimeError):
    pass


def _clean_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("_") or "role"


def _text(item: dict[str, Any], keys: tuple[str, ...]) -> str:
    return next((str(item[key]).strip() for key in keys if item.get(key)), "")


def _media_url(item: dict[str, Any], media_type: str) -> str:
    keys = (
        ("oss_url", "video_oss_url", "original_video_oss_url")
        if media_type == "video"
        else ("oss_url", "image_oss_url_1080w", "image_oss_url", "image_oss_url_original")
    )
    return _text(item, keys)


def _is_upload_placeholder(value: str) -> bool:
    return value.lower().startswith("[client upload]")


class RolePlatformClient:
    def __init__(self) -> None:
        self.vcms_base_url = settings.vcms_base_url.rstrip("/")
        self.platform_base_url = settings.platform_api_base_url.rstrip("/")

    async def _get(self, url: str, token: str) -> dict[str, Any]:
        if not token:
            raise RolePlatformError("角色平台访问密钥未配置。")
        try:
            async with httpx.AsyncClient(timeout=settings.role_sync_timeout_seconds) as client:
                response = await client.get(url, headers={"X-Push-Token": token, "Accept": "application/json"})
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RolePlatformError("角色平台请求失败。") from exc
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise RolePlatformError(str(payload.get("error", "角色平台响应无效。")))
        return payload

    async def roles(self) -> list[dict[str, Any]]:
        payload = await self._get(f"{self.vcms_base_url}/api/client/roles", settings.vcms_token.get_secret_value())
        return [item for item in payload.get("roles", []) if isinstance(item, dict)]

    async def find(self, query: str) -> list[dict[str, Any]]:
        value = query.strip()
        if not value:
            return []
        result = []
        for role in await self.roles():
            role_id = str(role.get("role_id", role.get("id", ""))).strip()
            name = str(role.get("name", "")).strip()
            if value == role_id or value == name:
                result.append(role)
        return result

    async def role(self, role_id: str) -> dict[str, Any]:
        matches = [item for item in await self.roles() if str(item.get("role_id", item.get("id", ""))).strip() == role_id]
        if len(matches) != 1:
            raise RolePlatformError("未找到唯一角色。")
        return matches[0]

    async def binding(self, role_id: str) -> dict[str, Any]:
        offset = 0
        matches: list[dict[str, Any]] = []
        token = settings.platform_api_token.get_secret_value()
        while True:
            url = f"{self.platform_base_url}/api/push/platform-account-bindings?platform=twitter&enabled=true&limit=500&offset={offset}"
            payload = await self._get(url, token)
            items = [item for item in payload.get("items", []) if isinstance(item, dict)]
            matches.extend(item for item in items if str(item.get("character_id", "")).strip() == role_id)
            total = int((payload.get("page") or {}).get("total", 0) or 0)
            if not items or offset + len(items) >= total:
                break
            offset += len(items)
        if len(matches) != 1:
            raise RolePlatformError("未找到唯一的已启用 Twitter 账号绑定。")
        if not str(matches[0].get("profileid", "")).strip():
            raise RolePlatformError("Twitter 绑定未提供 Profile ID。")
        return matches[0]

    async def media(self, role_id: str) -> dict[str, Any]:
        return await self._get(
            f"{self.vcms_base_url}/api/client/roles/{role_id}/media", settings.vcms_token.get_secret_value()
        )


class RoleSyncService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.client = RolePlatformClient()

    async def create_from_role_id(self, role_id: str) -> ManagedRole:
        remote = await self.client.role(role_id)
        binding = await self.client.binding(role_id)
        profile_id = str(binding["profileid"]).strip()
        duplicate = await self.session.scalar(select(ManagedRole).where(ManagedRole.profile_id == profile_id, ManagedRole.role_id != role_id))
        if duplicate:
            raise RolePlatformError("该 Twitter Profile 已被其他角色使用。")
        role = await self.session.scalar(select(ManagedRole).where(ManagedRole.role_id == role_id))
        username = str(binding.get("account_name", "")).strip().lstrip("@") or f"role_{role_id}"
        account = await self.session.scalar(select(XAccount).where(XAccount.username == username))
        if account is None:
            account = XAccount(username=username, display_name=str(remote.get("name") or role_id), provider="role_platform", daily_limit=settings.default_daily_post_limit)
            self.session.add(account)
            await self.session.flush()
        if role is None:
            role = ManagedRole(role_id=role_id, name=str(remote.get("name") or role_id), profile_id=profile_id, account_id=account.id)
            self.session.add(role)
        role.name = str(remote.get("name") or role_id)
        role.profile_id = profile_id
        role.account_id = account.id
        role.x_account = username
        role.language = str(binding.get("publish_language") or "en")
        account_metadata = account.metadata_json if isinstance(account.metadata_json, dict) else {}
        role.region = normalize_role_region(
            remote.get("region"),
            binding.get("region"),
            account_metadata.get("region"),
            role.region,
        )
        role.persona = str(remote.get("persona_profile") or remote.get("character_prompt") or "")
        role.source_metadata = {"role": remote, "binding": {key: value for key, value in binding.items() if key != "profileid"}}
        role.sync_status = "catalog_ready"
        await self.session.flush()
        return role

    async def catalog(self, role: ManagedRole) -> list[RoleMediaAsset]:
        payload = await self.client.media(role.role_id)
        result: list[RoleMediaAsset] = []
        for media_type, items in (("image", payload.get("images", [])), ("video", payload.get("videos", []))):
            for index, item in enumerate(items if isinstance(items, list) else [], 1):
                if not isinstance(item, dict):
                    continue
                source_id = str(item.get(f"{media_type}_id") or index)
                url = _media_url(item, media_type)
                asset = await self.session.scalar(select(RoleMediaAsset).where(RoleMediaAsset.role_id == role.id, RoleMediaAsset.source_type == media_type, RoleMediaAsset.source_id == source_id))
                if asset is None:
                    asset = RoleMediaAsset(role_id=role.id, source_type=media_type, source_id=source_id)
                    self.session.add(asset)
                asset.filename = Path(urlparse(url).path).name if url else ""
                asset.remote_url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest() if url else ""
                caption = _text(item, ("caption", "caption_text"))
                source_description = _text(item, ("description", f"{media_type}_description"))
                prompt_summary = _text(item, (f"{media_type}_prompt_summary", f"{media_type}_prompt", "prompt"))
                asset.description = caption or source_description
                asset.caption_text = caption
                asset.prompt_summary = "" if _is_upload_placeholder(prompt_summary) else prompt_summary
                asset.metadata_json = item
                result.append(asset)
        await self.session.flush()
        availability = list(
            (await self.session.scalars(select(RoleMediaAsset.available).where(RoleMediaAsset.role_id == role.id))).all()
        )
        role.sync_status = "ready" if availability and all(availability) else "catalog_ready"
        return result

    async def download(self, role: ManagedRole) -> dict[str, int]:
        payload = await self.client.media(role.role_id)
        root = Path(settings.media_root).resolve() / f"role_{role.role_id}_{_clean_name(role.name)}"
        downloaded = skipped = failed = 0
        await self.catalog(role)
        for media_type, items in (("image", payload.get("images", [])), ("video", payload.get("videos", []))):
            for index, item in enumerate(items if isinstance(items, list) else [], 1):
                if not isinstance(item, dict):
                    continue
                source_id = str(item.get(f"{media_type}_id") or index)
                url = _media_url(item, media_type)
                asset = await self.session.scalar(select(RoleMediaAsset).where(RoleMediaAsset.role_id == role.id, RoleMediaAsset.source_type == media_type, RoleMediaAsset.source_id == source_id))
                if asset is None or not url:
                    failed += 1
                    continue
                suffix = Path(urlparse(url).path).suffix or (".mp4" if media_type == "video" else ".jpg")
                path = root / f"{media_type}s" / f"{media_type}_{source_id}{suffix.lower()}"
                if path.is_file() and path.stat().st_size:
                    skipped += 1
                else:
                    try:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        async with httpx.AsyncClient(timeout=settings.role_sync_timeout_seconds, follow_redirects=True) as client:
                            response = await client.get(url)
                            response.raise_for_status()
                        path.write_bytes(response.content)
                        if not path.stat().st_size:
                            raise RolePlatformError("素材下载为空文件。")
                        downloaded += 1
                    except (OSError, httpx.HTTPError):
                        failed += 1
                        continue
                asset.local_path = str(path)
                asset.available = path.is_file() and path.stat().st_size > 0
        role.sync_status = "ready" if failed == 0 else "partial"
        await self.session.flush()
        return {"downloaded": downloaded, "skipped": skipped, "failed": failed}
