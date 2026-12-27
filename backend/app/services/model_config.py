"""Persist the Web console's shared model configuration."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pydantic import SecretStr

from app.core.config import settings

MODEL_OPTIONS = ["qwen3.6-flash", "qwen-plus", "qwen-max", "qwen-turbo"]
AGENT_MODEL_FIELDS = (
    "agent_router_model",
    "agent_chat_model",
    "agent_status_model",
    "agent_data_model",
    "agent_planner_model",
    "agent_content_model",
    "agent_analysis_model",
    "agent_advice_model",
    "agent_review_model",
)


def _config_path() -> Path:
    return Path(os.path.expandvars(settings.model_config_path)).expanduser()


def _secret_path() -> Path:
    path = _config_path()
    return path.with_name(f"{path.stem}.secrets{path.suffix}")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        temporary_path = Path(handle.name)
    temporary_path.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _validate_base_url(value: str) -> str:
    normalized = value.strip().rstrip("/")
    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("模型 Base URL 必须是有效的 HTTP 或 HTTPS 地址")
    if parsed.username or parsed.password:
        raise ValueError("模型 Base URL 不能包含账号或密码")
    return normalized


def _apply(configuration: dict[str, Any]) -> None:
    provider = str(configuration.get("provider") or settings.llm_provider).strip().lower()
    base_url = _validate_base_url(str(configuration.get("base_url") or settings.llm_base_url))
    model = str(configuration.get("model") or settings.llm_model).strip()
    if not provider or not model:
        raise ValueError("模型服务商和模型名称不能为空")
    settings.llm_provider = provider
    settings.llm_base_url = base_url
    settings.llm_model = model
    settings.llm_temperature = float(configuration.get("temperature", settings.llm_temperature))
    settings.llm_max_tokens = int(configuration.get("max_tokens", settings.llm_max_tokens))
    settings.llm_timeout_seconds = int(configuration.get("timeout_seconds", settings.llm_timeout_seconds))
    api_key = configuration.get("api_key")
    if api_key is not None:
        settings.llm_api_key = SecretStr(str(api_key))
    for field in AGENT_MODEL_FIELDS:
        setattr(settings, field, model)


def public_model_configuration() -> dict[str, Any]:
    model_options = list(dict.fromkeys([settings.llm_model, *MODEL_OPTIONS]))
    return {
        "provider": settings.llm_provider,
        "base_url": settings.llm_base_url,
        "model": settings.llm_model,
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
        "timeout_seconds": settings.llm_timeout_seconds,
        "api_key_configured": bool(settings.llm_api_key.get_secret_value()),
        "available_models": model_options,
    }


def load_model_configuration() -> dict[str, Any]:
    path = _config_path()
    if not path.is_file():
        return public_model_configuration()
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError("模型配置文件格式无效")
    secret_path = _secret_path()
    try:
        secret_payload = json.loads(secret_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        secret_payload = {}
    api_key = secret_payload.get("api_key") if isinstance(secret_payload, dict) else None
    # API keys are secrets and must never be read from the public model
    # configuration file.  Older versions wrote the key there as a fallback;
    # requiring the dedicated secret file prevents accidental re-use of a
    # leaked configuration copy.
    _apply({**payload, "api_key": api_key})
    return public_model_configuration()


def save_model_configuration(configuration: dict[str, Any]) -> dict[str, Any]:
    current_key = settings.llm_api_key.get_secret_value()
    api_key = configuration.pop("api_key", None)
    clear_api_key = bool(configuration.pop("clear_api_key", False))
    persisted_key = "" if clear_api_key else str(api_key or current_key)
    payload = {key: value for key, value in configuration.items() if key != "api_key"}
    _apply({**payload, "api_key": persisted_key})
    path = _config_path()
    _write_json(path, payload)
    secret_path = _secret_path()
    if persisted_key:
        _write_json(secret_path, {"api_key": persisted_key})
    else:
        secret_path.unlink(missing_ok=True)
    return public_model_configuration()
