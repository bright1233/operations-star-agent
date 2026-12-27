import json
from pathlib import Path

from app.agent.graph import agent_graph, validate_plan
from app.core.config import settings
from app.services.locks import account_locks
from app.services.reply_policy import (
    available_daily_replies,
    select_reply_candidates,
    validate_reply_schedule,
)
from app.tools.adapters import (
    XAutoPostAdapter,
    enrich_publish_result,
    execute_registered_tool,
    load_reply_drafts,
)
from app.tools.base import ToolContext, ToolResult
from app.worker.tasks import execute_tool


def test_competitor_request_is_not_misclassified_as_post() -> None:
    result = agent_graph.invoke({"user_input": "analyze competitor posts"})
    assert result["intent"] == "competitor_analysis"
    assert result["selected_tools"] == ["x.competitor.analyze"]
    assert result["approval_required"] is False


def test_write_request_requires_approval() -> None:
    result = agent_graph.invoke({"user_input": "create post"})
    assert result["intent"] == "post"
    assert result["approval_required"] is True
    assert result["plan"]["dry_run"] is True


def test_main_post_analysis_selects_read_only_tool() -> None:
    result = agent_graph.invoke({"user_input": "分析最近的主贴表现"})
    assert result["intent"] == "main_post_analysis"
    assert result["selected_tools"] == ["x.main_post.analyze"]
    assert result["approval_required"] is False


def test_reply_analysis_is_separate_from_reply_drafting() -> None:
    result = agent_graph.invoke({"user_input": "分析回复和父贴关系"})
    assert result["intent"] == "reply_analysis"
    assert result["selected_tools"] == ["x.reply.analyze"]
    assert result["approval_required"] is False


def test_engagement_request_selects_execution_tool() -> None:
    result = agent_graph.invoke({"user_input": "创建自动浏览互动任务"})
    assert result["intent"] == "engagement"
    assert result["selected_tools"] == ["x.engagement.run"]
    assert result["approval_required"] is True


def test_engagement_analysis_remains_read_only() -> None:
    result = agent_graph.invoke({"user_input": "分析最近的互动数据"})
    assert result["intent"] == "engagement_analysis"
    assert result["selected_tools"] == ["x.engagement.analyze"]
    assert result["approval_required"] is False


def test_validate_plan_enforces_registered_tools_and_write_gates() -> None:
    result = validate_plan(
        {
            "intent": "post",
            "account_ids": ["acct-1"],
            "risk_level": "read",
            "plan": {
                "intent": "post",
                "tools": ["x.post.publish", "shell.exec"],
                "target_accounts": ["acct-1"],
                "dry_run": False,
            },
        }
    )
    assert result["selected_tools"] == ["x.post.publish"]
    assert result["risk_level"] == "write_high"
    assert result["approval_required"] is True
    assert result["plan"]["dry_run"] is True
    assert result["errors"][0]["code"] == "TOOL_NOT_REGISTERED"


def test_post_adapter_is_disabled_without_external_execution_flag() -> None:
    result = execute_registered_tool(
        "x.post.generate",
        {"role_id": "demo-role", "text": "draft"},
        ToolContext(request_id="test-1", user_id="test-user"),
    )
    assert result.error_code == "EXTERNAL_EXECUTION_DISABLED"


def test_engagement_adapter_is_disabled_without_external_execution_flag() -> None:
    result = execute_registered_tool(
        "x.engagement.run",
        {"account_ids": ["acct-1"]},
        ToolContext(request_id="engagement-test", user_id="test-user"),
    )
    assert result.error_code == "EXTERNAL_EXECUTION_DISABLED"


def test_engagement_adapter_translates_runner_settings(tmp_path, monkeypatch) -> None:
    from app.core.config import settings

    root = tmp_path / "x-auto-engagement"
    root.mkdir()
    settings_file = root / "settings.json"
    settings_file.write_text('{"allowLive": true, "dailyLikeLimit": 1}', encoding="utf-8")
    account_registry = tmp_path / "web-accounts.json"
    account_registry.write_text('{"accounts": [{"accountId": "acct-1", "profileId": "profile-1", "enabled": true}]}', encoding="utf-8")
    monkeypatch.setattr(settings, "engagement_root", str(root))
    monkeypatch.setattr(settings, "engagement_settings_path", str(settings_file))
    monkeypatch.setattr(settings, "existing_accounts_path", str(tmp_path / "accounts.json"))
    captured: dict = {}

    def fake_run(command, cwd, context, env=None, pid_file=None):
        captured.update({"command": command, "cwd": cwd, "context": context, "pid_file": pid_file})
        settings_index = command.index("--settings-file") + 1
        captured["runner_settings"] = json.loads(Path(command[settings_index]).read_text(encoding="utf-8"))
        return ToolResult(True, data={"stdout": "acct-1: seen=2 liked=0 wouldLike=1\n", "stderr": ""})

    monkeypatch.setattr(XAutoPostAdapter, "_run", staticmethod(fake_run))
    result = execute_registered_tool(
        "x.engagement.run",
        {
            "account_ids": ["acct-1"],
            "window_start": "09:00",
            "window_end": "22:00",
            "session_duration_min_seconds": 30,
            "session_duration_max_seconds": 45,
            "like_probability": 0.2,
            "excluded_text_patterns": ["giveaway"],
            "account_registry_path": str(account_registry),
        },
        ToolContext(request_id="engagement-test", user_id="test-user", allow_external_execution=True),
    )
    assert result.success is True
    assert result.metrics["seen"] == 2
    assert result.metrics["would_like"] == 1
    assert "web_engagement_runner.py" in " ".join(captured["command"])
    assert "--runtime-root" in captured["command"]
    assert "--live" not in captured["command"]
    assert str(captured["pid_file"]).endswith("engagement_process.pid")

    live_result = execute_registered_tool(
        "x.engagement.run",
        {"account_ids": ["acct-1"], "account_registry_path": str(account_registry)},
        ToolContext(
            request_id="engagement-live-test",
            user_id="test-user",
            dry_run=False,
            approved=True,
            allow_external_execution=True,
        ),
    )
    assert live_result.success is True
    assert "--live" in captured["command"]
    assert captured["runner_settings"]["liveAllowedAccountIds"] == ["acct-1"]


def test_competitor_adapter_aggregates_extension_metrics() -> None:
    result = execute_registered_tool(
        "x.competitor.analyze",
        {
            "items": [
                {"id": "1", "text": "one", "likeCount": 10, "replyCount": 2, "repostCount": 1, "viewCount": 100, "timestamp": "2026-08-24T10:00:00Z"},
                {"id": "2", "text": "two", "likeCount": 4, "replyCount": 1, "repostCount": 0, "viewCount": 50, "timestamp": "2026-08-24T11:00:00Z"},
            ]
        },
        ToolContext(request_id="test-analysis", user_id="test-user"),
    )
    assert result.success is True
    assert result.data["count"] == 2
    assert result.data["totals"]["engagement"] == 18
    assert result.data["top_posts"][0]["id"] == "1"


def test_main_post_and_reply_analysis_adapters_share_structured_contract() -> None:
    main_post = execute_registered_tool(
        "x.main_post.analyze",
        {"items": [{"id": "post-1", "text": "post", "likes": 6}]},
        ToolContext(request_id="main-post-analysis", user_id="test-user"),
    )
    reply = execute_registered_tool(
        "x.reply.analyze",
        {"replies": [{"id": "reply-1", "text": "reply", "likes": 2}]},
        ToolContext(request_id="reply-analysis", user_id="test-user"),
    )
    assert main_post.success is True
    assert main_post.data["count"] == 1
    assert main_post.data["totals"]["likes"] == 6
    assert reply.success is True
    assert reply.data["count"] == 1
    assert reply.data["totals"]["likes"] == 2


def test_reply_publish_is_gated_by_approval_and_live_mode() -> None:
    result = execute_registered_tool(
        "x.reply.publish",
        {},
        ToolContext(request_id="reply-test", user_id="test-user", approved=False, dry_run=False),
    )
    assert result.error_code == "APPROVAL_REQUIRED"
    result = execute_registered_tool(
        "x.reply.publish",
        {},
        ToolContext(request_id="reply-test", user_id="test-user", approved=True, dry_run=True),
    )
    assert result.error_code == "LIVE_REQUIRED"


def test_reply_publish_uses_task_scoped_wrapper(monkeypatch) -> None:
    captured: dict = {}

    def fake_run(command, cwd, context, env=None, **kwargs):
        captured.update({"command": command, "cwd": cwd, "context": context, "env": env})
        result_file = Path(command[command.index("--result-file") + 1])
        result_file.write_text(
            json.dumps({"success": True, "posted": 1, "total": 1, "published": [{"account_id": "acct-1", "target_post_id": "tweet-1"}]}),
            encoding="utf-8",
        )
        return ToolResult(True)

    monkeypatch.setattr(XAutoPostAdapter, "_run", staticmethod(fake_run))
    result = execute_registered_tool(
        "x.reply.publish",
        {
            "browser_profiles": [{"account_id": "acct-1", "profile_id": "profile-1", "cdp_endpoint": "http://127.0.0.1:9222"}],
            "drafts": [
                {
                    "account_id": "acct-1",
                    "target_post_id": "tweet-1",
                    "url": "https://x.com/i/status/tweet-1",
                    "english": "reply",
                }
            ]
        },
        ToolContext(request_id="reply-publish", user_id="test-user", approved=True, dry_run=False, allow_external_execution=True),
    )
    assert result.success is True
    assert result.data["draft_count"] == 1
    command_text = " ".join(captured["command"])
    assert "app.tools.x_reply_runner" in command_text
    assert "publish" in command_text
    assert "hermes" not in command_text.lower()


def test_reply_publish_output_marks_partial_success() -> None:
    parsed = enrich_publish_result(ToolResult(True, data={"stdout": "POSTING COMPLETE: 1/3 replies posted.", "stderr": ""}))
    assert parsed.success is False
    assert parsed.error_code == "PARTIAL_SUCCESS"
    assert parsed.metrics == {"posted": 1, "total": 3}


def test_worker_blocks_live_writes_when_global_switch_is_disabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "global_dry_run", False)
    monkeypatch.setattr(settings, "global_write_enabled", False)
    result = execute_tool.run(
        "x.post.publish",
        {},
        {"approved": True, "dry_run": False},
    )
    assert result["error_code"] == "GLOBAL_WRITE_DISABLED"


def test_reply_draft_adapter_uses_selenium_cdp_runner(monkeypatch, tmp_path) -> None:
    captured: dict = {}

    def fake_run(command, cwd, context, env=None, **_kwargs):
        captured.update({"command": command, "cwd": cwd, "context": context, "env": env})
        request_file = Path(command[command.index("--request-file") + 1])
        result_file = Path(command[command.index("--result-file") + 1])
        captured["payload"] = json.loads(request_file.read_text(encoding="utf-8"))
        result_file.write_text(
            json.dumps({"success": True, "draft_count": 1, "drafts": [{"account_id": "acct-1", "english": "draft"}]}),
            encoding="utf-8",
        )
        return ToolResult(True)

    monkeypatch.setattr(settings, "allow_existing_tool_execution", True)
    monkeypatch.setattr(settings, "web_runtime_root", str(tmp_path / "runtime"))
    monkeypatch.setattr(XAutoPostAdapter, "_run", staticmethod(fake_run))
    result = execute_registered_tool(
        "x.reply.draft",
        {
            "account_ids": ["acct-1"],
            "browser_profiles": [{"account_id": "acct-1", "profile_id": "profile-1", "cdp_endpoint": "http://127.0.0.1:9222"}],
            "window_start": "23:00",
            "window_end": "07:00",
        },
        ToolContext(request_id="reply-draft", user_id="test-user", allow_external_execution=True),
    )

    assert result.success is True
    assert "app.tools.x_reply_runner" in " ".join(captured["command"])
    assert captured["payload"]["browser_profiles"][0]["profile_id"] == "profile-1"
    assert captured["context"].dry_run is True


def test_reply_policy_filters_duplicates_replied_and_excluded_candidates() -> None:
    selection = select_reply_candidates(
        [
            {"id": "1", "text": "normal"},
            {"id": "1", "text": "duplicate"},
            {"tweetId": "2", "text": "already handled"},
            {"id": "3", "text": "giveaway announcement"},
            {"id": "4", "text": "useful topic"},
        ],
        replied_ids={"2"},
        excluded_text_patterns=["giveaway"],
        limit=10,
    )
    assert [item["id"] for item in selection.candidates] == ["1", "4"]
    assert selection.skipped == {"invalid": 0, "duplicate": 1, "already_replied": 1, "excluded": 1}


def test_reply_policy_validates_schedule_and_daily_remaining() -> None:
    result = validate_reply_schedule(
        window_start="23:00", window_end="07:00", interval_min_seconds=600, interval_max_seconds=900
    )
    assert result["interval_max_seconds"] == 900
    assert available_daily_replies(daily_limit=10, completed_today=7, requested=10) == 3


def test_account_locks_acquire_in_sorted_order_and_release(monkeypatch) -> None:
    class FakeRedis:
        def __init__(self):
            self.values = {}
            self.set_keys = []
            self.released = []

        def set(self, key, token, *, nx, ex):
            assert nx is True
            assert ex > 0
            self.set_keys.append(key)
            if key in self.values:
                return False
            self.values[key] = token
            return True

        def eval(self, _script, _numkeys, key, token):
            if self.values.get(key) == token:
                self.released.append(key)
                del self.values[key]
                return 1
            return 0

    fake = FakeRedis()
    monkeypatch.setattr("app.services.locks.Redis.from_url", lambda _url, **_kwargs: fake)
    with account_locks(["acct-b", "acct-a", "acct-a"], "request-1"):
        assert fake.set_keys == ["x_agent_ops:account_lock:acct-a", "x_agent_ops:account_lock:acct-b"]
    assert fake.released == ["x_agent_ops:account_lock:acct-b", "x_agent_ops:account_lock:acct-a"]


def test_reply_draft_loader_ignores_stale_and_sensitive_fields(tmp_path) -> None:
    state_dir = tmp_path / "runtime" / "acct-1" / "state"
    state_dir.mkdir(parents=True)
    draft_file = state_dir / "drafts.json"
    draft_file.write_text(
        '[{"id":"tweet-1","url":"https://x.com/i/status/1","authorName":"Author","authorHandle":"@author","english":"Reply","chinese":"回复","photoPath":"C:\\\\secret\\\\photo.jpg"}]',
        encoding="utf-8",
    )
    drafts, counts = load_reply_drafts(tmp_path / "runtime", ["acct-1"])
    assert counts == {"acct-1": 1}
    assert drafts[0]["target_post_id"] == "tweet-1"
    assert "photoPath" not in drafts[0]
