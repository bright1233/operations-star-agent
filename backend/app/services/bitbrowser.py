"""Fixed-endpoint BitBrowser discovery used by the operations backend."""

from __future__ import annotations

from typing import Any

import httpx

from app.core.config import settings


class BitBrowserError(RuntimeError):
    pass


async def list_profiles() -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=settings.browser_health_timeout_seconds) as client:
            response = await client.post(f"{settings.bitbrowser_api_url.rstrip('/')}/browser/list", json={"page": 0, "pageSize": 100})
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise BitBrowserError("BitBrowser 本地 API 不可用。") from exc
    if not isinstance(payload, dict) or not payload.get("success"):
        raise BitBrowserError("BitBrowser Profile 列表读取失败。")
    return [item for item in (payload.get("data") or {}).get("list", []) if isinstance(item, dict)]


async def open_profile(profile_id: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                f"{settings.bitbrowser_api_url.rstrip('/')}/browser/open",
                json={"id": profile_id, "queue": True},
            )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise BitBrowserError("BitBrowser Profile 启动请求失败。") from exc
    address = str((payload.get("data") or {}).get("http") or "").strip() if isinstance(payload, dict) else ""
    if not isinstance(payload, dict) or not payload.get("success") or not address:
        message = str(payload.get("msg") or "未返回 CDP 地址") if isinstance(payload, dict) else "响应无效"
        raise BitBrowserError(f"BitBrowser Profile 启动失败：{message}")
    return f"http://{address.lstrip('/')}"


async def check_api_available() -> bool:
    """Cheap health probe so callers can distinguish API downtime from open failures."""
    try:
        async with httpx.AsyncClient(timeout=settings.browser_health_timeout_seconds) as client:
            response = await client.post(f"{settings.bitbrowser_api_url.rstrip('/')}/browser/list", json={"page": 0, "pageSize": 1})
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return False
    return isinstance(payload, dict) and bool(payload.get("success"))


async def find_remote_profile(profile_id: str) -> dict[str, Any] | None:
    """Return the raw BitBrowser profile entry, or None when it does not exist."""
    for item in await list_profiles():
        if str(item.get("id", item.get("profileId", ""))).strip() == profile_id:
            return item
    return None


async def check_cdp_ready(cdp_endpoint: str) -> dict[str, Any]:
    """Verify the DevTools endpoint answers /json/version with a WebSocket URL."""
    endpoint = str(cdp_endpoint or "").rstrip("/")
    if not endpoint:
        return {"ready": False, "error_code": "CDP_NOT_READY", "message": "未提供 CDP 地址。"}
    try:
        async with httpx.AsyncClient(timeout=settings.browser_cdp_ready_timeout_seconds) as client:
            response = await client.get(f"{endpoint}/json/version")
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return {"ready": False, "error_code": "CDP_NOT_READY", "message": "CDP /json/version 未就绪。"}
    ws_url = str(payload.get("webSocketDebuggerUrl") or "").strip() if isinstance(payload, dict) else ""
    if not ws_url:
        return {"ready": False, "error_code": "CDP_NOT_READY", "message": "CDP 响应缺少 webSocketDebuggerUrl。"}
    return {"ready": True, "webSocketDebuggerUrl": ws_url, "browser": str(payload.get("Browser", ""))}
