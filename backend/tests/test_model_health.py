from pydantic import SecretStr

from app.core.config import settings
from app.services.model_health import model_health


def test_model_health_reports_disabled_providers_without_secrets(monkeypatch) -> None:
    monkeypatch.setattr(settings, "llm_api_key", SecretStr(""))
    result = model_health(probe=False)
    assert result["probe"] is False
    assert result["llm"]["status"] in {"disabled", "incomplete"}
    assert result["vision"]["status"] in {"disabled", "incomplete"}
    assert "api_key" not in str(result).lower()


def test_model_health_probe_uses_models_endpoint_without_returning_key(monkeypatch) -> None:
    monkeypatch.setattr(settings, "llm_provider", "local_openai")
    monkeypatch.setattr(settings, "llm_base_url", "http://model.local/v1")
    monkeypatch.setattr(settings, "llm_model", "demo-model")
    monkeypatch.setattr(settings, "llm_api_key", SecretStr("secret-value"))
    monkeypatch.setattr(settings, "vision_enabled", False)

    class Response:
        def raise_for_status(self):
            return None

    class Client:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def get(self, url, headers):
            assert url == "http://model.local/v1/models"
            assert headers["Authorization"] == "Bearer secret-value"
            return Response()

    monkeypatch.setattr("app.services.model_health.httpx.Client", Client)
    result = model_health(probe=True)
    assert result["llm"]["status"] == "healthy"
    assert result["llm"]["reachable"] is True
    assert "secret-value" not in str(result)
