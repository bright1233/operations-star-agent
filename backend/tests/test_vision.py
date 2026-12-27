import pytest
from pydantic import SecretStr

from app.agent.vision import VisionClient, VisionClientError, _validate_image_url
from app.core.config import settings
from app.tools.adapters import execute_registered_tool
from app.tools.base import ToolContext


def test_vision_rejects_private_addresses() -> None:
    with pytest.raises(VisionClientError, match="private or reserved"):
        _validate_image_url("https://127.0.0.1/image.png")


def test_vision_client_downloads_image_and_validates_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "vision_enabled", True)
    monkeypatch.setattr(settings, "vision_provider", "openai_compatible")
    monkeypatch.setattr(settings, "vision_base_url", "https://vision.example/v1")
    monkeypatch.setattr(settings, "vision_api_key", SecretStr("vision-key"))
    monkeypatch.setattr(settings, "vision_model", "vision-model")
    monkeypatch.setattr(settings, "vision_allowed_hosts", "images.example")
    monkeypatch.setattr("app.agent.vision.socket.getaddrinfo", lambda *args, **kwargs: [(None, None, None, None, ("93.184.216.34", 443))])

    class FakeResponse:
        def __init__(self):
            self.status_code = 200
            self.headers = {"content-type": "image/png"}
            self.content = b"png-bytes"

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": '{"description":"A chart","tags":["chart"],"risk_flags":[]}'}}]}

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def get(self, *_args, **_kwargs):
            return FakeResponse()

        def post(self, *_args, **_kwargs):
            return FakeResponse()

    monkeypatch.setattr("app.agent.vision.httpx.Client", FakeClient)
    result = VisionClient().analyze_url("https://images.example/chart.png")
    assert result.description == "A chart"
    assert result.tags == ["chart"]


def test_vision_adapter_requires_external_execution_flag() -> None:
    result = execute_registered_tool(
        "media.image.analyze",
        {"image_url": "https://images.example/chart.png"},
        ToolContext(request_id="vision-test", user_id="test-user"),
    )
    assert result.error_code == "EXTERNAL_EXECUTION_DISABLED"
