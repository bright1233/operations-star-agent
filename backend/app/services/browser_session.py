"""Synchronous BitBrowser CDP session helpers for Celery browser tools."""

from __future__ import annotations

import os
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.core.config import settings
from app.core.metrics import BROWSER_SESSION_ATTEMPTS


class BrowserSessionError(RuntimeError):
    def __init__(self, code: str, message: str, *, attempts: int = 0, endpoint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.attempts = attempts
        self.endpoint = endpoint


def _classify_open_failure(status_code: int | None, message: str) -> str:
    normalized = str(message or "").casefold()
    if status_code in {401, 403}:
        return "BITBROWSER_UNAUTHORIZED"
    if status_code == 404 or any(word in normalized for word in ("not found", "不存在", "找不到", "不存在该")):
        return "PROFILE_NOT_FOUND"
    return "PROFILE_OPEN_FAILED"


def ensure_cdp_endpoint(
    profile_id: str,
    *,
    known_endpoint: str = "",
    attempts: int | None = None,
) -> str:
    """Reuse an open Profile or start it, then verify the DevTools endpoint."""
    profile_id = str(profile_id or "").strip()
    if not profile_id:
        raise BrowserSessionError("PROFILE_NOT_BOUND", "目标账号没有绑定 BitBrowser Profile。")
    limit = max(1, int(attempts or settings.browser_prepare_max_attempts))
    endpoints = [str(known_endpoint or "").strip().rstrip("/")]
    errors: list[str] = []
    last_error_code = "CDP_NOT_READY"
    with httpx.Client(timeout=max(5, settings.browser_health_timeout_seconds)) as client:
        for attempt in range(limit):
            if attempt == 0 and endpoints[0]:
                candidates = [endpoints[0]]
            else:
                try:
                    response = client.post(
                        f"{settings.bitbrowser_api_url.rstrip('/')}/browser/open",
                        json={"id": profile_id, "queue": True},
                        timeout=60,
                    )
                    response.raise_for_status()
                    payload = response.json()
                    address = str((payload.get("data") or {}).get("http") or "").strip()
                    if not payload.get("success") or not address:
                        errors.append(str(payload.get("msg") or "BitBrowser 未返回 CDP 地址"))
                        time.sleep(settings.browser_prepare_retry_base_seconds * (2**attempt))
                        continue
                    endpoint = address if "://" in address else f"http://{address}"
                    candidates = [endpoint.rstrip("/")]
                    endpoints[0] = candidates[0]
                except httpx.ConnectError as exc:
                    last_error_code = "BITBROWSER_UNREACHABLE"
                    errors.append(str(exc))
                    time.sleep(settings.browser_prepare_retry_base_seconds * (2**attempt))
                    continue
                except httpx.HTTPStatusError as exc:
                    message = str(exc.response.text or exc)
                    last_error_code = _classify_open_failure(exc.response.status_code, message)
                    errors.append(message)
                    time.sleep(settings.browser_prepare_retry_base_seconds * (2**attempt))
                    continue
                except (httpx.HTTPError, ValueError, TypeError) as exc:
                    last_error_code = "PROFILE_OPEN_FAILED"
                    errors.append(str(exc))
                    time.sleep(settings.browser_prepare_retry_base_seconds * (2**attempt))
                    continue

            for endpoint in candidates:
                try:
                    probe = client.get(f"{endpoint}/json/version", timeout=settings.browser_cdp_ready_timeout_seconds)
                    probe.raise_for_status()
                    if str(probe.json().get("webSocketDebuggerUrl") or "").strip():
                        BROWSER_SESSION_ATTEMPTS.labels(stage="cdp", result="ready").inc()
                        return endpoint
                except (httpx.HTTPError, ValueError, TypeError) as exc:
                    errors.append(str(exc))
            time.sleep(settings.browser_prepare_retry_base_seconds * (2**attempt))
    detail = errors[-1] if errors else "未能取得有效 CDP 地址"
    if last_error_code == "BITBROWSER_UNREACHABLE":
        message = f"BitBrowser 本地 API 在 {limit} 次尝试后仍不可用：{detail[:300]}"
    elif last_error_code == "PROFILE_NOT_FOUND":
        message = f"BitBrowser 中不存在 Profile {profile_id}。"
    elif last_error_code == "PROFILE_OPEN_FAILED":
        message = f"BitBrowser Profile 在 {limit} 次尝试后仍未能打开：{detail[:300]}"
    else:
        message = f"BitBrowser Profile 在 {limit} 次尝试后仍未就绪：{detail[:300]}"
    BROWSER_SESSION_ATTEMPTS.labels(stage="cdp", result=last_error_code.lower()).inc()
    raise BrowserSessionError(last_error_code, message, attempts=limit)


def _chromedriver_path() -> Path | None:
    configured = str(getattr(settings, "browser_chromedriver_path", "") or "").strip()
    if configured and Path(configured).is_file():
        return Path(configured)
    appdata = Path(os.environ.get("APPDATA", ""))
    root = appdata / "BitBrowser" / "chromedriver"
    if not root.is_dir():
        return None
    candidates = [item for item in root.glob("**/chromedriver.exe") if item.is_file()]
    return max(candidates, key=lambda item: item.stat().st_mtime) if candidates else None


def attach_selenium(cdp_endpoint: str):
    """Attach Selenium to the already isolated BitBrowser Chromium Profile."""
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except ImportError as exc:
        raise BrowserSessionError("SELENIUM_UNAVAILABLE", "当前 Conda 环境未安装 Selenium。") from exc

    parsed = urlparse(cdp_endpoint if "://" in cdp_endpoint else f"http://{cdp_endpoint}")
    debugger_address = parsed.netloc
    if not debugger_address:
        raise BrowserSessionError("CDP_ADDRESS_INVALID", "CDP 地址格式无效。")
    options = Options()
    options.add_experimental_option("debuggerAddress", debugger_address)
    driver_path = _chromedriver_path()
    errors: list[str] = []
    if driver_path is not None:
        try:
            driver = webdriver.Chrome(service=Service(str(driver_path)), options=options)
            driver.set_page_load_timeout(45)
            return driver
        except Exception as exc:  # noqa: BLE001  # Selenium drivers expose several vendor-specific exceptions.
            errors.append(f"BitBrowser ChromeDriver: {exc}")
    try:
        driver = webdriver.Chrome(options=options)
        driver.set_page_load_timeout(45)
        return driver
    except Exception as exc:  # noqa: BLE001  # Selenium Manager is a fallback for managed drivers.
        errors.append(f"Selenium Manager: {exc}")
    raise BrowserSessionError("SELENIUM_ATTACH_FAILED", "; ".join(errors)[-700:])


def open_selenium_profile(profile_id: str, *, known_endpoint: str = ""):
    """Prepare CDP and attach Selenium with bounded reconnect attempts."""
    limit = max(1, int(settings.browser_prepare_max_attempts))
    errors: list[str] = []
    endpoint = str(known_endpoint or "").strip()
    for attempt in range(limit):
        try:
            endpoint = ensure_cdp_endpoint(
                profile_id,
                known_endpoint=endpoint if attempt == 0 else "",
                attempts=1,
            )
            driver = attach_selenium(endpoint)
            BROWSER_SESSION_ATTEMPTS.labels(stage="selenium", result="attached").inc()
            return driver
        except BrowserSessionError as exc:
            errors.append(str(exc))
            if exc.code in {"PROFILE_NOT_FOUND", "BITBROWSER_UNAUTHORIZED", "PROFILE_NOT_BOUND"}:
                raise
            if attempt + 1 < limit:
                time.sleep(settings.browser_prepare_retry_base_seconds * (2**attempt))
    BROWSER_SESSION_ATTEMPTS.labels(stage="selenium", result="attach_failed").inc()
    raise BrowserSessionError(
        "SELENIUM_ATTACH_FAILED",
        f"Selenium 在 {limit} 次连接尝试后仍无法附着 Profile：{'; '.join(errors)[-600:]}",
        attempts=limit,
        endpoint=endpoint,
    )
