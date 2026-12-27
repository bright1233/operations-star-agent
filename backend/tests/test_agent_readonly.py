import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import delete, select

from app.agent import readonly as readonly_module
from app.agent.readonly import (
    _account_diagnostics,
    _compact_answer,
    _date_range,
    _is_future_query,
    _is_write_request,
    _metric_coverage,
    _model_request_body,
    _qwen_answer,
    _qwen_answer_is_consistent,
    _readonly_model_timeout,
    _record_model_failure,
    _role_value_in_question,
    _summarize_task_issue,
    _task_scope_counts,
    _task_type_filter,
    build_presentation,
    classify_auto_intent,
    classify_node,
    run_content_agent,
    run_data_agent,
    run_status_agent,
)
from app.db import SessionLocal, init_db
from app.models import (
    AgentCheckpoint,
    AgentMessage,
    AgentRun,
    AgentThread,
    AnalysisItem,
    AnalysisRun,
    AuditLog,
    ContentItem,
    ManagedRole,
    MetricsDaily,
    Role,
    RoleMediaAsset,
    SocialActionEvent,
    Task,
    TaskTemplate,
    User,
    UserAccountScope,
    UserRole,
    XAccount,
)
from app.routers.agent import ask_readonly_agent, get_thread
from app.schemas import AgentAskRequest


def test_auto_route_prioritizes_operations_advice_over_data_terms() -> None:
    assert classify_auto_intent("根据近期数据，制定下一步运营优先级。") == (
        "advice",
        "Operations Advice Agent",
    )


def test_auto_route_sends_material_questions_to_content_agent() -> None:
    assert classify_auto_intent("Tessa Morgan有多少可用视频素材") == (
        "content",
        "Content Agent",
    )


@pytest.mark.parametrize(
    ("question", "intent", "specialist"),
    [
        ("你好", "chat", "Conversation Agent"),
        ("Tessa Morgan最近有哪些任务", "status", "Task Status Agent"),
        ("分析最近7天账号的发帖和互动数据", "analysis", "Data Analysis Agent"),
        ("根据失败任务给出下一步运营建议", "advice", "Operations Advice Agent"),
    ],
)
def test_auto_route_covers_representative_operator_questions(
    question: str, intent: str, specialist: str
) -> None:
    assert classify_auto_intent(question) == (intent, specialist)


@pytest.mark.asyncio
async def test_canonical_modes_route_to_unified_agents() -> None:
    task_state = await classify_node(
        {"user_input": "查看浏览器环境和任务状态", "mode": "task_environment"}
    )
    assert task_state["intent"] == "status"
    assert task_state["specialist"] == "Task & Environment Agent"

    combined_state = await classify_node(
        {"user_input": "分析哪些视频素材带来的互动效果最好", "mode": "data_content_analysis"}
    )
    assert combined_state["intent"] == "data_content"
    assert combined_state["specialist"] == "Data & Content Analysis Agent"


@pytest.mark.asyncio
async def test_qwen_fallback_is_explicitly_marked(monkeypatch) -> None:
    monkeypatch.setattr(readonly_module.settings, "llm_api_key", SecretStr(""))
    result = {"answer": "已查询 1 条记录。"}

    answer = await _qwen_answer(
        {"user_input": "分析数据"}, result, "qwen3.6-flash", "Data & Content Analysis Agent"
    )

    assert answer == "已查询 1 条记录。"
    assert result["model_analysis"] == {
        "provider": readonly_module.settings.llm_provider,
        "model": "qwen3.6-flash",
        "used": False,
        "fallback": True,
        "reason": "模型未配置或配置不完整",
    }


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (httpx.TimeoutException("timed out"), "模型接口请求超时"),
        (TimeoutError("timed out"), "模型接口请求超时"),
        (httpx.RequestError("connection failed"), "模型接口网络请求失败"),
        (ValueError("invalid response"), "模型响应格式无效"),
    ],
)
def test_model_failure_reason_is_actionable(error: Exception, reason: str) -> None:
    result = {}

    _record_model_failure(result, "qwen3.6-flash", error)

    assert result["model_analysis"]["reason"] == reason


def test_model_answer_is_compacted_for_operator_display() -> None:
    answer = "第一句结论。\n" + "这是重复的明细内容。" * 60

    compacted = _compact_answer(answer)

    assert len(compacted) <= 360
    assert compacted.startswith("第一句结论。")
    assert compacted.endswith("...")


def test_readonly_model_timeout_is_bounded() -> None:
    assert _readonly_model_timeout(8) <= 8
    assert _readonly_model_timeout(12) <= 12


def test_qwen_requests_disable_hidden_reasoning(monkeypatch) -> None:
    monkeypatch.setattr(readonly_module.settings, "llm_provider", "qwen")

    payload = _model_request_body({"model": "qwen3.6-flash"})

    assert payload["enable_thinking"] is False


def test_other_model_providers_do_not_receive_qwen_options(monkeypatch) -> None:
    monkeypatch.setattr(readonly_module.settings, "llm_provider", "openai")
    monkeypatch.setattr(readonly_module.settings, "llm_base_url", "https://example.com/v1")

    payload = _model_request_body({"model": "other-model"})

    assert "enable_thinking" not in payload


@pytest.mark.asyncio
async def test_qwen_stream_timeout_falls_back_to_verified_answer(monkeypatch) -> None:
    async def raise_timeout(_request_body, _queue, _max_chars):
        raise TimeoutError("model stalled")

    monkeypatch.setattr(readonly_module.settings, "llm_api_key", SecretStr("test-key"))
    monkeypatch.setattr(readonly_module, "_qwen_stream_completion", raise_timeout)
    result = {"answer": "已查询 2 条记录。"}

    answer = await _qwen_answer(
        {"user_input": "查询数据"}, result, "qwen3.6-flash", "Data Analysis Agent", asyncio.Queue()
    )

    assert answer == "已查询 2 条记录。"
    assert result["model_analysis"]["fallback"] is True
    assert result["model_analysis"]["reason"] == "模型接口请求超时"


def test_qwen_answer_scope_validation_rejects_unverified_role_claims() -> None:
    assert _qwen_answer_is_consistent("当前任务有 3 个。", {"role_filter": {}}) is True
    assert _qwen_answer_is_consistent("未匹配到指定角色。", {"role_filter": {}}) is False
    assert (
        _qwen_answer_is_consistent(
            "未找到角色。", {"role_filter": {"requested": "Unknown", "matched": False}}
        )
        is True
    )
    assert (
        _qwen_answer_is_consistent(
            "未找到角色。", {"role_filter": {"requested": "Tessa", "matched": True}}
        )
        is False
    )


def test_presentation_exposes_data_and_analysis_coverage() -> None:
    data_presentation = build_presentation(
        "data",
        {
            "cards": [],
            "chart": {"series": {}},
            "coverage": {
                "metric_rows": 4,
                "metric_days": 2,
                "start_date": "2026-08-01",
                "end_date": "2026-08-07",
            },
        },
    )
    analysis_presentation = build_presentation(
        "analysis",
        {"table": [{"id": "post-1"}], "coverage": {"kind": "main_post", "runs": 2, "items": 8}},
    )

    assert "4" in data_presentation["data_quality"]
    assert "2" in data_presentation["data_quality"]
    assert "8" in analysis_presentation["data_quality"]


def test_metric_coverage_reports_missing_dates() -> None:
    coverage = _metric_coverage(
        "2026-08-28", "2026-09-03", {"2026-08-30", "2026-08-31", "2026-09-01", "2026-09-02"}
    )

    assert coverage["expected_days"] == 7
    assert coverage["observed_days"] == 4
    assert coverage["coverage_rate"] == 57.1
    assert coverage["missing_dates"] == ["2026-08-28", "2026-08-29", "2026-09-03"]


def test_relative_task_dates_use_exact_calendar_ranges() -> None:
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()

    assert _date_range("昨天", None, None) == (
        (today - timedelta(days=1)).isoformat(),
        (today - timedelta(days=1)).isoformat(),
    )
    assert _date_range("今天", None, None) == (today.isoformat(), today.isoformat())
    assert _date_range("本周", None, None) == (
        (today - timedelta(days=today.weekday())).isoformat(),
        today.isoformat(),
    )


@pytest.mark.parametrize("question", ["自动评论任务成功率", "评论任务失败率", "commenttask status"])
def test_comment_task_aliases_use_reply_task_type(question: str) -> None:
    assert _task_type_filter(question) == "x.reply.draft"


def test_explicit_date_range_is_parsed_and_reversed_range_is_rejected() -> None:
    assert _date_range("查询 2026-09-01 到 2026-09-07 的数据", None, None) == (
        "2026-09-01",
        "2026-09-07",
    )
    with pytest.raises(ValueError, match="开始日期晚于结束日期"):
        _date_range("查询 2026-09-10 到 2026-09-01 的数据", None, None)


def test_future_query_is_detected_without_falling_back_to_history() -> None:
    assert _is_future_query("查询未来30天的运营数据") is True


def test_task_scope_distinguishes_account_assignment() -> None:
    tasks = [
        SimpleNamespace(target_accounts=["acct-1"]),
        SimpleNamespace(target_accounts=[]),
        SimpleNamespace(target_accounts=["missing-account"]),
    ]

    assert _task_scope_counts(tasks, {"acct-1"}) == {
        "all_tasks": 3,
        "account_related_tasks": 1,
        "unassigned_tasks": 1,
        "unmatched_tasks": 1,
    }


def test_role_reference_does_not_match_another_ascii_role_name() -> None:
    assert _role_value_in_question("Tessa Morgan最近有哪些任务", "Tessa Morgan") is True
    assert _role_value_in_question("Tessa Morgan最近有哪些任务", "Tessa") is False
    assert _role_value_in_question("role 163 tasks", "163") is True
    assert _role_value_in_question("role 1630 tasks", "163") is False


@pytest.mark.parametrize(
    "question",
    [
        "Leah Morgan现在有哪些任务",
        "Leah Morgan今天有哪些任务",
        "Leah Morgan昨天执行了哪些任务",
    ],
)
def test_role_reference_ignores_time_words_after_exact_role_name(question: str) -> None:
    assert _role_value_in_question(question, "Leah Morgan") is True


def test_write_request_is_routed_to_task_environment_guide() -> None:
    assert _is_write_request("请创建一个自动发帖任务") is True


@pytest.mark.asyncio
async def test_explicit_mode_cannot_bypass_write_guard() -> None:
    state = await classify_node({"user_input": "请创建一个自动发帖任务", "mode": "chat"})
    assert state["intent"] == "write"
    assert state["specialist"] == "Task & Environment Agent"


def test_account_diagnostics_distinguish_external_status(tmp_path, monkeypatch) -> None:
    accounts_path = tmp_path / "accounts.json"
    accounts_path.write_text(
        '{"accounts": [{"accountId": "source-1", "enabled": false}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(readonly_module.settings, "existing_accounts_path", str(accounts_path))
    account = SimpleNamespace(
        id="account-1",
        username="leah",
        display_name="Leah",
        status="active",
        metadata_json={"source_account_id": "source-1"},
    )
    profile = SimpleNamespace(account_id="account-1", status="active")
    diagnostics = _account_diagnostics([account], [profile])
    assert diagnostics[0]["console_status"] == "active"
    assert diagnostics[0]["external_status"] == "disabled"
    assert diagnostics[0]["issues"] == []
    assert diagnostics[0]["source_note"] == "旧系统账号已停用，仅供参考，不影响 Web 执行"


@pytest.mark.asyncio
async def test_status_agent_filters_tasks_by_exact_role() -> None:
    await init_db()
    email = f"role-status-{uuid4()}@example.com"
    async with SessionLocal() as session:
        admin_role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert admin_role is not None
        user = User(email=email, password_hash="test", display_name="Role status")
        tessa_account = XAccount(username=f"tessa_{uuid4().hex[:8]}", display_name="Tessa account")
        leah_account = XAccount(username=f"leah_{uuid4().hex[:8]}", display_name="Leah account")
        session.add_all([user, tessa_account, leah_account])
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=admin_role.id))
        tessa = readonly_module.ManagedRole(
            role_id="163",
            name="Tessa Morgan",
            profile_id=f"profile-tessa-{uuid4().hex[:8]}",
            account_id=tessa_account.id,
        )
        leah = readonly_module.ManagedRole(
            role_id="195",
            name="Leah Morgan",
            profile_id=f"profile-leah-{uuid4().hex[:8]}",
            account_id=leah_account.id,
        )
        session.add_all([tessa, leah])
        await session.flush()
        session.add(
            MetricsDaily(
                account_id=tessa_account.id,
                metric_date=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
                likes=7,
                posts=7,
            )
        )
        session.add(
            MetricsDaily(
                account_id=leah_account.id,
                metric_date=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
                likes=99,
                posts=99,
            )
        )
        session.add(
            RoleMediaAsset(
                role_id=tessa.id,
                source_type="video",
                source_id="video-1",
                filename="tessa.mp4",
                description="Tessa original description",
                prompt_summary="Do not display this prompt",
                available=True,
            )
        )
        session.add(
            ContentItem(
                account_id=tessa_account.id,
                created_by=user.id,
                body="Tessa generated copy",
                source="qwen",
            )
        )
        tessa_task = Task(
            type="x.post.publish",
            status="failed",
            created_by=user.id,
            target_accounts=[tessa_account.id],
            params={"role_id": tessa.id},
            last_error="role 163 is disabled",
        )
        legacy_tessa_task = Task(
            type="x.engagement.run",
            status="success",
            created_by=user.id,
            target_accounts=[tessa_account.id],
            params={"role_id": "163"},
        )
        leah_task = Task(
            type="x.post.publish",
            status="success",
            created_by=user.id,
            target_accounts=[leah_account.id],
            params={"role_id": leah.id},
        )
        unassigned_task = Task(
            type="x.post.publish",
            status="success",
            created_by=user.id,
            target_accounts=[],
            params={},
        )
        session.add_all([tessa_task, legacy_tessa_task, leah_task, unassigned_task])
        await session.commit()

        result = await run_status_agent(
            {"user_input": "Tessa Morgan最近有哪些任务", "session": session, "user": user}
        )

        assert result["role_filter"] == {
            "requested": "Tessa Morgan",
            "matched": True,
            "name": "Tessa Morgan",
            "role_id": "163",
            "managed_role_id": tessa.id,
        }
        assert result["cards"][0] == {"key": "tasks", "label": "任务总数", "value": 2}
        assert len(result["table"]) == 2
        assert result["task_scope"]["all_tasks"] == 2
        assert result["task_scope"]["unassigned_tasks"] == 0

        session.add_all(
            [
                TaskTemplate(
                    name=f"Leah task {index}",
                    type="x.post.publish",
                    created_by=user.id,
                    target_accounts=[leah_account.id],
                    params={"managed_role_id": leah.id},
                    dry_run=False,
                    enabled=False,
                )
                for index in range(3)
            ]
        )
        await session.commit()
        current_tasks = await run_status_agent(
            {"user_input": "Leah Morgan现在有哪些任务", "session": session, "user": user}
        )
        assert current_tasks["task_view"] == "templates"
        assert current_tasks["cards"][0] == {"key": "tasks", "label": "任务数量", "value": 3}
        assert current_tasks["cards"][2] == {"key": "paused_tasks", "label": "已暂停", "value": 3}
        assert len(current_tasks["table"]) == 3

        post_tasks = await run_status_agent(
            {"user_input": "Tessa Morgan最近的自动发帖任务", "session": session, "user": user}
        )
        assert post_tasks["task_filter"]["type"] == "x.post.publish"
        assert len(post_tasks["table"]) == 1

        data_result = await run_data_agent(
            {"user_input": "Tessa Morgan最近7天的数据", "session": session, "user": user}
        )
        data_cards = {card["key"]: card["value"] for card in data_result["cards"]}
        assert data_result["role_filter"]["name"] == "Tessa Morgan"
        assert data_cards["accounts"] == 1
        assert data_cards["posts"] == 7
        assert len(data_result["table"]) == 1

        content_result = await run_content_agent(
            {"user_input": "Tessa Morgan有多少可用视频素材", "session": session, "user": user}
        )
        content_cards = {card["key"]: card["value"] for card in content_result["cards"]}
        assert content_result["role_filter"]["name"] == "Tessa Morgan"
        assert content_cards["assets"] == 1
        assert content_cards["available_assets"] == 1
        assert content_result["table"][0]["描述"] == "Tessa original description"
        assert "Do not display this prompt" not in content_result["table"][0]["描述"]

        unknown_content = await run_content_agent(
            {"user_input": "Unknown Morgan有多少视频素材", "session": session, "user": user}
        )
        assert unknown_content["role_filter"]["matched"] is False
        assert unknown_content["table"] == []

        by_role_id = await run_status_agent(
            {"user_input": "163最近有哪些任务", "session": session, "user": user}
        )
        assert by_role_id["role_filter"]["matched"] is True
        assert by_role_id["role_filter"]["role_id"] == "163"
        assert len(by_role_id["table"]) == 2

        all_tasks = await run_status_agent(
            {"user_input": "最近有哪些任务", "session": session, "user": user}
        )
        assert all_tasks["role_filter"]["matched"] is False
        assert all_tasks["role_filter"]["requested"] == ""
        assert all_tasks["cards"][0]["value"] == 4

        unknown = await run_status_agent(
            {"user_input": "Unknown Morgan最近有哪些任务", "session": session, "user": user}
        )
        assert unknown["role_filter"]["requested"] == "Unknown Morgan"
        assert unknown["role_filter"]["matched"] is False
        assert unknown["table"] == []
        assert unknown["cards"][0]["value"] == 0

        await session.execute(delete(Task).where(Task.created_by == user.id))
        await session.execute(delete(TaskTemplate).where(TaskTemplate.created_by == user.id))
        await session.execute(delete(ContentItem).where(ContentItem.created_by == user.id))
        await session.execute(
            delete(RoleMediaAsset).where(RoleMediaAsset.role_id.in_([tessa.id, leah.id]))
        )
        await session.execute(
            delete(MetricsDaily).where(
                MetricsDaily.account_id.in_([tessa_account.id, leah_account.id])
            )
        )
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(ManagedRole).where(ManagedRole.id.in_([tessa.id, leah.id])))
        await session.execute(
            delete(XAccount).where(XAccount.id.in_([tessa_account.id, leah_account.id]))
        )
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_readonly_graph_emits_native_stream_events(monkeypatch) -> None:
    async def fake_stream(request_body, queue, max_chars):
        assert request_body["model"]
        assert max_chars == 280
        await queue.put({"event": "delta", "content": "流式回答"})
        return "流式回答"

    monkeypatch.setattr(readonly_module, "_qwen_stream_completion", fake_stream)
    monkeypatch.setattr(readonly_module.settings, "llm_api_key", SecretStr("test-key"))
    queue = asyncio.Queue()
    state = await readonly_module.readonly_agent_graph.ainvoke(
        {"user_input": "你好", "mode": "chat", "stream_queue": queue}
    )
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())

    assert [event["event"] for event in events] == ["meta", "delta"]
    assert state["result"]["answer"] == "流式回答"


@pytest.mark.parametrize(
    ("status", "error", "category"),
    [
        ("failed", "RuntimeError: role 163 already has an active browser task", "浏览器任务冲突"),
        ("failed", "RuntimeError: Profile abc is busy", "浏览器任务冲突"),
        ("failed", "No browser profile is bound to account(s): acct-1", "浏览器环境未绑定"),
        ("failed", "ValueError: role 163 is disabled", "角色已停用"),
        ("failed", "ValueError: unknown roleId: 9bf5b3d5", "角色映射缺失"),
        ("failed", "Command timed out after 120 seconds", "执行超时"),
        ("cancelled", "Cancelled because the task template was paused", "任务已取消"),
    ],
)
def test_task_issue_summary_hides_executor_tracebacks(
    status: str, error: str, category: str
) -> None:
    issue = _summarize_task_issue(status, error)

    assert issue["category"] == category
    assert "Traceback" not in issue["summary"]
    assert issue["action"]


@pytest.mark.asyncio
async def test_readonly_agent_answers_data_and_does_not_create_task() -> None:
    await init_db()
    email = f"readonly-{uuid4()}@example.com"
    metric_date = (datetime.now(ZoneInfo("Asia/Shanghai")).date() - timedelta(days=1)).isoformat()
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=email, password_hash="test", display_name="Readonly")
        account = XAccount(username=f"readonly_{uuid4().hex[:8]}", display_name="Readonly account")
        session.add_all([user, account])
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        session.add(
            MetricsDaily(
                account_id=account.id,
                metric_date=metric_date,
                likes=12,
                replies=3,
                posts=2,
            )
        )
        await session.commit()

        response = await ask_readonly_agent(
            AgentAskRequest(message="查最近7天的账号数据", account_ids=[account.id]),
            session,
            user,
        )

        assert response.intent == "data"
        assert response.specialist == "Data Analysis Agent"
        assert response.cards[0]["value"] == 1
        assert any(card["key"] == "likes" and card["value"] == 12 for card in response.cards)
        assert response.warnings == []
        assert await session.scalar(select(Task).where(Task.created_by == user.id)) is None

        await session.execute(
            delete(AgentCheckpoint).where(
                AgentCheckpoint.run_id.in_(
                    select(AgentRun.id).where(
                        AgentRun.thread_id.in_(
                            select(AgentThread.id).where(AgentThread.user_id == user.id)
                        )
                    )
                )
            )
        )
        await session.execute(
            delete(AgentMessage).where(
                AgentMessage.thread_id.in_(
                    select(AgentThread.id).where(AgentThread.user_id == user.id)
                )
            )
        )
        await session.execute(
            delete(AgentRun).where(
                AgentRun.thread_id.in_(select(AgentThread.id).where(AgentThread.user_id == user.id))
            )
        )
        await session.execute(delete(AgentThread).where(AgentThread.user_id == user.id))
        await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
        await session.execute(delete(MetricsDaily).where(MetricsDaily.account_id == account.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()


@pytest.mark.asyncio
async def test_data_agent_separates_published_comments_from_received_comments() -> None:
    await init_db()
    email = f"comment-metrics-{uuid4()}@example.com"
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=email, password_hash="test", display_name="Comment metrics")
        account = XAccount(username=f"comment_{uuid4().hex[:8]}", display_name="Comment account")
        session.add_all([user, account])
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        task = Task(
            type="x.reply.draft",
            status="partial_success",
            created_by=user.id,
            target_accounts=[account.id],
            params={"execution_summary": {"published": 2, "total": 3}},
        )
        session.add(task)
        await session.flush()
        session.add(
            MetricsDaily(
                account_id=account.id,
                metric_date=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
                replies=4,
                posts=1,
            )
        )
        session.add(
            SocialActionEvent(
                task_id=task.id,
                account_id=account.id,
                action_type="comment",
                target_platform_id="target-1",
                metric_date=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
                status="success",
            )
        )
        await session.commit()

        result = await run_data_agent(
            {"user_input": "查询最近7天账号数据", "account_ids": [account.id], "session": session, "user": user}
        )
        cards = {card["key"]: card["value"] for card in result["cards"]}
        assert cards["published_comments"] == 2
        assert cards["replies"] == 4
        assert result["table"][0]["published_comments"] == 2


@pytest.mark.asyncio
async def test_readonly_agent_routes_analysis_from_saved_items() -> None:
    await init_db()
    email = f"analysis-readonly-{uuid4()}@example.com"
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=email, password_hash="test", display_name="Analysis readonly")
        session.add(user)
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        run = AnalysisRun(kind="competitor", requested_by=user.id, status="completed")
        session.add(run)
        await session.flush()
        session.add(
            AnalysisItem(
                run_id=run.id,
                kind="competitor",
                item_key="post-1",
                platform_id="post-1",
                author_handle="competitor",
                text="A useful post",
                likes=10,
                replies=2,
                reposts=1,
                views=100,
                engagement=13,
            )
        )
        await session.commit()

        response = await ask_readonly_agent(
            AgentAskRequest(message="分析竞品最近表现"),
            session,
            user,
        )

        assert response.intent == "analysis"
        assert response.specialist == "Data Analysis Agent"
        assert response.chart["kind"] == "competitor"
        assert response.sources

        await session.execute(
            delete(AgentCheckpoint).where(
                AgentCheckpoint.run_id.in_(
                    select(AgentRun.id).where(
                        AgentRun.thread_id.in_(
                            select(AgentThread.id).where(AgentThread.user_id == user.id)
                        )
                    )
                )
            )
        )
        await session.execute(
            delete(AgentMessage).where(
                AgentMessage.thread_id.in_(
                    select(AgentThread.id).where(AgentThread.user_id == user.id)
                )
            )
        )
        await session.execute(
            delete(AgentRun).where(
                AgentRun.thread_id.in_(select(AgentThread.id).where(AgentThread.user_id == user.id))
            )
        )
        await session.execute(delete(AgentThread).where(AgentThread.user_id == user.id))
        await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
        await session.execute(delete(AnalysisItem).where(AnalysisItem.run_id == run.id))
        await session.execute(delete(AnalysisRun).where(AnalysisRun.id == run.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_readonly_agent_rejects_unassigned_account_scope() -> None:
    await init_db()
    email = f"agent-scope-{uuid4()}@example.com"
    async with SessionLocal() as session:
        operator_role = await session.scalar(select(Role).where(Role.name == "operator"))
        assert operator_role is not None
        user = User(email=email, password_hash="test", display_name="Scoped agent")
        allowed = XAccount(username=f"agent_allowed_{uuid4().hex[:8]}", display_name="Allowed")
        denied = XAccount(username=f"agent_denied_{uuid4().hex[:8]}", display_name="Denied")
        session.add_all([user, allowed, denied])
        await session.flush()
        session.add_all(
            [
                UserRole(user_id=user.id, role_id=operator_role.id),
                UserAccountScope(user_id=user.id, account_id=allowed.id),
            ]
        )
        await session.commit()

        with pytest.raises(HTTPException) as error:
            await ask_readonly_agent(
                AgentAskRequest(message="查询账号数据", account_ids=[denied.id]),
                session,
                user,
            )
        assert error.value.status_code == 404
        assert (
            await session.scalar(select(AgentThread).where(AgentThread.user_id == user.id)) is None
        )

        await session.execute(delete(UserAccountScope).where(UserAccountScope.user_id == user.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.execute(delete(XAccount).where(XAccount.id.in_([allowed.id, denied.id])))
        await session.commit()


@pytest.mark.asyncio
async def test_readonly_agent_write_request_never_creates_task() -> None:
    await init_db()
    email = f"agent-write-guard-{uuid4()}@example.com"
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "operator"))
        assert role is not None
        user = User(email=email, password_hash="test", display_name="Write guard")
        session.add(user)
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        await session.commit()

        response = await ask_readonly_agent(
            AgentAskRequest(message="请创建一个自动发帖任务", mode="chat"),
            session,
            user,
        )

        assert response.intent == "write"
        assert "任务中心" in response.answer
        assert await session.scalar(select(Task).where(Task.created_by == user.id)) is None

        await session.execute(
            delete(AgentCheckpoint).where(
                AgentCheckpoint.run_id.in_(
                    select(AgentRun.id).where(
                        AgentRun.thread_id.in_(
                            select(AgentThread.id).where(AgentThread.user_id == user.id)
                        )
                    )
                )
            )
        )
        await session.execute(
            delete(AgentMessage).where(
                AgentMessage.thread_id.in_(
                    select(AgentThread.id).where(AgentThread.user_id == user.id)
                )
            )
        )
        await session.execute(
            delete(AgentRun).where(
                AgentRun.thread_id.in_(select(AgentThread.id).where(AgentThread.user_id == user.id))
            )
        )
        await session.execute(delete(AgentThread).where(AgentThread.user_id == user.id))
        await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
        await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
        await session.execute(delete(User).where(User.id == user.id))
        await session.commit()


@pytest.mark.asyncio
async def test_agent_thread_is_not_visible_to_another_user() -> None:
    await init_db()
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "operator"))
        assert role is not None
        owner = User(
            email=f"agent-owner-{uuid4()}@example.com", password_hash="test", display_name="Owner"
        )
        other = User(
            email=f"agent-other-{uuid4()}@example.com", password_hash="test", display_name="Other"
        )
        session.add_all([owner, other])
        await session.flush()
        session.add_all(
            [
                UserRole(user_id=owner.id, role_id=role.id),
                UserRole(user_id=other.id, role_id=role.id),
            ]
        )
        thread = AgentThread(user_id=owner.id, title="Private thread", account_scope=[])
        session.add(thread)
        await session.commit()
        await session.refresh(thread)

        with pytest.raises(HTTPException) as error:
            await get_thread(thread.id, session, other)
        assert error.value.status_code == 404

        await session.execute(delete(AgentThread).where(AgentThread.id == thread.id))
        await session.execute(delete(UserRole).where(UserRole.user_id.in_([owner.id, other.id])))
        await session.execute(delete(User).where(User.id.in_([owner.id, other.id])))
        await session.commit()
