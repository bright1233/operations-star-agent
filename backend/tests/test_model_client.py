import pytest
from pydantic import SecretStr

from app.agent.graph import agent_graph
from app.agent.model import ModelClientError, ModelPlan, StructuredModelClient, _extract_json
from app.core.config import settings


def test_extract_json_accepts_markdown_fenced_response() -> None:
    assert _extract_json('```json\n{"intent": "post"}\n```') == {"intent": "post"}


def test_model_is_disabled_without_provider_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "llm_provider", "qwen")
    monkeypatch.setattr(settings, "llm_api_key", SecretStr(""))
    client = StructuredModelClient()
    assert client.enabled is False
    assert client.plan(user_input="create a post", account_ids=[]) is None


def test_structured_model_plan_uses_allowlisted_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "choices": [
                    {
                        "message": {
                            "content": '{"intent":"competitor_analysis","selected_tools":["x.competitor.analyze"],"risk_level":"read","approval_required":false,"steps":["analyze"]}'
                        }
                    }
                ]
            }

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def post(self, url, *, headers, json):
            captured.update({"url": url, "headers": headers, "json": json})
            return FakeResponse()

    monkeypatch.setattr(settings, "llm_provider", "openai_compatible")
    monkeypatch.setattr(settings, "llm_base_url", "https://llm.example/v1")
    monkeypatch.setattr(settings, "llm_api_key", SecretStr("test-key"))
    monkeypatch.setattr(settings, "llm_model", "planner-model")
    monkeypatch.setattr(settings, "agent_planner_model", "planner-model")
    monkeypatch.setattr("app.agent.model.httpx.Client", lambda **_kwargs: FakeClient())

    plan = StructuredModelClient().plan(user_input="analyze competitors", account_ids=["acct-1"])

    assert plan is not None
    assert plan.selected_tools == ["x.competitor.analyze"]
    assert captured["url"] == "https://llm.example/v1/chat/completions"
    assert captured["json"]["model"] == "planner-model"
    assert captured["headers"]["Authorization"] == "Bearer test-key"


def test_content_generation_returns_validated_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": '{"candidates":["one","two"],"notes":"ok"}'}}]}

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def post(self, *_args, **_kwargs):
            return FakeResponse()

    monkeypatch.setattr(settings, "llm_provider", "openai_compatible")
    monkeypatch.setattr(settings, "llm_base_url", "https://llm.example/v1")
    monkeypatch.setattr(settings, "llm_api_key", SecretStr("test-key"))
    monkeypatch.setattr(settings, "llm_model", "text-model")
    monkeypatch.setattr(settings, "agent_content_model", "content-model")
    monkeypatch.setattr("app.agent.model.httpx.Client", lambda **_kwargs: FakeClient())

    result = StructuredModelClient().generate_candidates(
        brief="Announce a new feature", language="English", count=2, max_length=100
    )

    assert result is not None
    assert result.candidates == ["one", "two"]


def test_model_rejects_unregistered_tools() -> None:
    with pytest.raises(ModelClientError):
        StructuredModelClient._validate_tools(ModelPlan(intent="bad", selected_tools=["shell.exec"]))


def test_model_plan_risk_is_raised_to_selected_tool_risk() -> None:
    plan = ModelPlan(intent="post", selected_tools=["x.post.publish"], risk_level="read")
    StructuredModelClient._validate_tools(plan)
    assert plan.risk_level == "write_high"
    assert plan.approval_required is True


def test_graph_rejects_model_target_outside_authorized_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeClient:
        def plan(self, **_kwargs):
            return ModelPlan(
                intent="post",
                selected_tools=["x.post.generate"],
                risk_level="write_high",
                approval_required=True,
                target_accounts=["unauthorized"],
            )

    monkeypatch.setattr("app.agent.graph.get_structured_model_client", lambda: FakeClient())
    result = agent_graph.invoke({"user_input": "create post", "account_ids": ["authorized"]})
    assert result["plan"]["planner"] == "rules"
    assert result["errors"][0]["code"] == "MODEL_PLAN_FAILED"
