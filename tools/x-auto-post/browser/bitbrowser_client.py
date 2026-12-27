from __future__ import annotations

import json
import time
from urllib.error import URLError
from urllib.request import Request, urlopen


def _post_json(url: str, payload: dict, timeout: int) -> dict:
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def health_check(api_url: str) -> None:
    try:
        payload = _post_json(f"{api_url.rstrip('/')}/health", {}, 10)
    except URLError as error:
        raise RuntimeError(f"BitBrowser is unavailable: {error}") from error
    if not payload.get("success"):
        raise RuntimeError(f"BitBrowser health check failed: {payload}")


def wait_for_cdp(cdp_url: str, timeout_seconds: int = 60) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_error = ""
    while time.monotonic() < deadline:
        try:
            with urlopen(f"{cdp_url.rstrip('/')}/json/version", timeout=5) as response:
                if json.load(response).get("webSocketDebuggerUrl"):
                    return
        except (URLError, ValueError, json.JSONDecodeError) as error:
            last_error = str(error)
        time.sleep(2)
    raise RuntimeError(f"CDP did not become ready: {last_error}")


def list_profiles(api_url: str) -> list[dict]:
    payload = _post_json(f"{api_url.rstrip('/')}/browser/list", {"page": 0, "pageSize": 100}, 15)
    if not payload.get("success"):
        raise RuntimeError(f"BitBrowser profile list failed: {payload}")
    return list((payload.get("data") or {}).get("list") or [])


def open_profile(api_url: str, profile_id: str, attempts: int = 3) -> str:
    """Return a usable CDP endpoint, opening the Profile if it is not already running."""
    if not profile_id:
        raise ValueError("bitBrowserProfileId is required")
    last_error = ""
    for attempt in range(1, attempts + 1):
        try:
            payload = _post_json(f"{api_url.rstrip('/')}/browser/open", {"id": profile_id, "queue": True}, 60)
            address = str((payload.get("data") or {}).get("http") or "").strip()
            if not payload.get("success") or not address:
                raise RuntimeError(f"BitBrowser did not return a CDP endpoint: {payload}")
            cdp_url = f"http://{address.lstrip('/')}"
            wait_for_cdp(cdp_url)
            return cdp_url
        except (RuntimeError, URLError, ValueError, json.JSONDecodeError) as error:
            last_error = str(error)
            if attempt < attempts:
                time.sleep(attempt * 3)
    raise RuntimeError(f"BitBrowser could not open Profile {profile_id} after {attempts} attempts: {last_error}")


def ensure_profile(api_url: str, profile_id: str) -> str:
    """Preflight a known Profile and automatically open it when it has no usable CDP."""
    health_check(api_url)
    profiles = list_profiles(api_url)
    if not any(str(profile.get("id", "")) == profile_id for profile in profiles):
        raise RuntimeError(f"BitBrowser Profile was not found: {profile_id}")
    return open_profile(api_url, profile_id)
