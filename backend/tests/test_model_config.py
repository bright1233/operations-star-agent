import json

import pytest
from pydantic import SecretStr

from app.core.config import settings
from app.services.model_config import (
    AGENT_MODEL_FIELDS,
    load_model_configuration,
    save_model_configuration,
)


def test_model_configuration_persists_without_exposing_api_key(monkeypatch, tmp_path) -> None:
    config_path = tmp_path / "model_config.json"
    monkeypatch.setattr(settings, "model_config_path", str(config_path))
    monkeypatch.setattr(settings, "llm_api_key", SecretStr("existing-key"))
    for field in AGENT_MODEL_FIELDS:
        monkeypatch.setattr(settings, field, "old-model")

    result = save_model_configuration(
        {
            "provider": "qwen",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1/",
            "model": "qwen-plus",
            "temperature": 0.4,
            "max_tokens": 4096,
            "timeout_seconds": 90,
            "api_key": "updated-key",
            "clear_api_key": False,
        }
    )

    assert result["model"] == "qwen-plus"
    assert result["base_url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert result["api_key_configured"] is True
    assert "updated-key" not in str(result)
    assert all(getattr(settings, field) == "qwen-plus" for field in AGENT_MODEL_FIELDS)
    assert "api_key" not in json.loads(config_path.read_text(encoding="utf-8"))
    secret_path = config_path.with_name("model_config.secrets.json")
    assert json.loads(secret_path.read_text(encoding="utf-8"))["api_key"] == "updated-key"

    monkeypatch.setattr(settings, "llm_model", "temporary-model")
    loaded = load_model_configuration()
    assert loaded["model"] == "qwen-plus"


def test_model_configuration_rejects_non_http_base_url(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings, "model_config_path", str(tmp_path / "model_config.json"))

    with pytest.raises(ValueError, match="Base URL"):
        save_model_configuration(
            {
                "provider": "qwen",
                "base_url": "file:///local/model",
                "model": "qwen3.6-flash",
                "temperature": 0.2,
                "max_tokens": 2048,
                "timeout_seconds": 60,
            }
        )
