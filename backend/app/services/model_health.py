"""Configuration and optional connectivity checks for model providers."""

from __future__ import annotations

from typing import Any

import httpx

from app.agent.model import get_structured_model_client
from app.agent.vision import get_vision_client
from app.core.config import settings


def _provider_check(
    *,
    name: str,
    provider: str,
    base_url: str,
    model: str,
    api_key: str,
    enabled: bool,
    probe: bool,
) -> dict[str, Any]:
    provider = provider or "disabled"
    if not enabled:
        status = "disabled" if provider in {"", "disabled", "none"} else "incomplete"
        detail = "Provider is disabled" if status == "disabled" else "Provider, base URL, model or key is incomplete"
        return {"name": name, "provider": provider, "model": model or None, "configured": False, "reachable": None, "status": status, "detail": detail}
    if not probe:
        return {"name": name, "provider": provider, "model": model, "configured": True, "reachable": None, "status": "configured", "detail": "Configuration is complete; probe not requested"}
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        with httpx.Client(timeout=min(settings.llm_timeout_seconds, 5.0)) as client:
            response = client.get(f"{base_url.rstrip('/')}/models", headers=headers)
        response.raise_for_status()
    except (httpx.HTTPError, ValueError) as exc:
        return {"name": name, "provider": provider, "model": model, "configured": True, "reachable": False, "status": "unreachable", "detail": str(exc)[:300]}
    return {"name": name, "provider": provider, "model": model, "configured": True, "reachable": True, "status": "healthy", "detail": "Provider responded to the models probe"}


def model_health(*, probe: bool = False) -> dict[str, Any]:
    llm = get_structured_model_client()
    vision = get_vision_client()
    return {
        "probe": probe,
        "llm": _provider_check(
            name="llm",
            provider=llm.provider,
            base_url=llm.base_url,
            model=llm.model,
            api_key=llm.api_key,
            enabled=llm.enabled,
            probe=probe,
        ),
        "vision": _provider_check(
            name="vision",
            provider=vision.provider,
            base_url=vision.base_url,
            model=vision.model,
            api_key=vision.api_key,
            enabled=vision.enabled,
            probe=probe,
        ),
    }
