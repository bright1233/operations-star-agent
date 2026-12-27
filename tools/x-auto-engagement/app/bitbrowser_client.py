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


def ensure_profile(api_url: str, profile_id: str) -> str:
    if not profile_id:
        raise ValueError("profileId is required")
    try:
        health = _post_json(f"{api_url.rstrip('/')}/health", {}, 10)
    except URLError as error:
        raise RuntimeError(f"BitBrowser is unavailable: {error}") from error
    if not health.get("success"):
        raise RuntimeError("BitBrowser health check failed")

    last_error = ""
    for attempt in range(1, 4):
        try:
            result = _post_json(
                f"{api_url.rstrip('/')}/browser/open", {"id": profile_id, "queue": True}, 60
            )
            address = str((result.get("data") or {}).get("http") or "").strip()
            if not result.get("success") or not address:
                raise RuntimeError("BitBrowser did not return a CDP endpoint")
            cdp_url = f"http://{address.lstrip('/')}"
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                try:
                    with urlopen(f"{cdp_url}/json/version", timeout=5) as response:
                        if json.load(response).get("webSocketDebuggerUrl"):
                            return cdp_url
                except (URLError, ValueError, json.JSONDecodeError):
                    pass
                time.sleep(2)
            raise RuntimeError("CDP did not become ready")
        except (RuntimeError, URLError, ValueError, json.JSONDecodeError) as error:
            last_error = str(error)
            if attempt < 3:
                time.sleep(attempt * 3)
    raise RuntimeError(f"Could not open Profile {profile_id}: {last_error}")
