import json
from pathlib import Path

from pydantic import SecretStr

from app.tools.adapters import XAutoPostAdapter, XAutoPostPublishAdapter, _tool_error_message
from app.tools.base import ToolContext, ToolResult


def test_post_publish_passes_model_settings_only_to_child_environment(tmp_path, monkeypatch) -> None:
    root = tmp_path / "x-auto-post"
    (root / "config").mkdir(parents=True)
    (root / "config" / "roles.json").write_text(
        json.dumps({"roles": [{"roleId": "195", "region": "US", "enabled": False}]}),
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    child_envs: list[dict[str, str]] = []

    def fake_run(command, _cwd, _context, env=None, **_kwargs):
        child_envs.append(dict(env or {}))
        if "create" in command:
            return ToolResult(True, data={"stdout": "taskId=external-1 status=scheduled"})
        return ToolResult(True, data={"stdout": "taskId=external-1 status=published"})

    monkeypatch.setattr("app.tools.adapters.settings.x_auto_post_root", str(root))
    monkeypatch.setattr("app.tools.adapters.settings.web_runtime_root", str(runtime_root))
    monkeypatch.setattr("app.tools.adapters.settings.llm_api_key", SecretStr("task-key"))
    monkeypatch.setattr("app.tools.adapters.settings.llm_base_url", "https://model.example/v1")
    monkeypatch.setattr("app.tools.adapters.settings.llm_model", "test-model")
    monkeypatch.setattr(XAutoPostAdapter, "_run", staticmethod(fake_run))

    result = XAutoPostPublishAdapter().execute(
        {"role_id": "195", "media_type": "video"},
        ToolContext(
            request_id="post-task-config",
            user_id="user-1",
            dry_run=False,
            approved=True,
            allow_external_execution=True,
        ),
    )

    assert result.success is True
    assert len(child_envs) == 2
    assert all(env["X_AUTO_POST_MODEL_API_KEY"] == "task-key" for env in child_envs)
    assert all(env["X_AUTO_POST_MODEL_BASE_URL"] == "https://model.example/v1" for env in child_envs)
    assert not list((runtime_root / "tasks" / "post-task-config").glob("*hermes*"))


def test_tool_error_message_hides_traceback() -> None:
    output = "Traceback (most recent call last):\nCopyGenerationError: invalid model output"
    assert _tool_error_message(output) == "invalid model output"
