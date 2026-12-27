import pytest

from app.agent import readonly
from app.agent.contracts import AgentPolicyError
from app.agent.harness import ToolCallPolicy, authorize_tool_call, evaluate_tool_call
from app.agent.supervisor import is_task_action_request, supervisor_graph


def test_supervisor_routes_task_changes_to_confirmed_action_flow() -> None:
    assert is_task_action_request("暂停任务 task-12345")
    result = supervisor_graph.invoke({"user_input": "暂停任务 task-12345", "mode": "auto"})
    assert result["route"] == "action"
    assert result["supervisor_decision"]["need_human_confirmation"] is True
    assert result["selected_agents"] == ["task_control_agent"]


def test_supervisor_routes_natural_immediate_post_request_to_action_flow() -> None:
    result = supervisor_graph.invoke({"user_input": "今天下午5点发一条视频", "mode": "auto"})
    assert result["route"] == "action"
    assert result["selected_agents"] == ["task_planning_agent", "browser_environment_agent"]


def test_supervisor_keeps_how_to_questions_readonly() -> None:
    assert not is_task_action_request("如何发布一条视频")


def test_supervisor_routes_readonly_query_to_one_specialist() -> None:
    result = supervisor_graph.invoke({"user_input": "查询账号数据总览", "mode": "auto"})
    assert result["route"] == "readonly"
    assert result["selected_agents"] == ["data_agent"]


def test_harness_rejects_unapproved_live_write_but_allows_dry_run() -> None:
    live = ToolCallPolicy(
        tool_name="x.reply.publish",
        account_ids=("account-1",),
        dry_run=False,
        approved=False,
        external_execution_enabled=True,
    )
    with pytest.raises(AgentPolicyError, match="Approval is required"):
        authorize_tool_call(live)
    authorize_tool_call(
        ToolCallPolicy(
            tool_name="x.reply.publish",
            account_ids=("account-1",),
            dry_run=True,
            approved=False,
            external_execution_enabled=True,
        )
    )


def test_harness_returns_auditable_policy_decision():
    decision = evaluate_tool_call(
        ToolCallPolicy(
            tool_name="x.reply.publish",
            account_ids=("account-1",),
            dry_run=False,
            approved=True,
            external_execution_enabled=True,
            permissions=("task.execute", "content.reply"),
            request_id="run-1",
            environment_ready=True,
        )
    )
    assert decision.allowed is True
    assert decision.policy_version == "harness-v2"
    assert {"registry", "approval", "rbac", "browser_environment", "idempotency"}.issubset(decision.checks)


@pytest.mark.asyncio
async def test_advice_agents_handoff_evidence_to_synthesis(monkeypatch) -> None:
    async def status_agent(_state):
        return {"cards": [{"key": "failed_tasks", "value": 2}], "sources": ["tasks"], "warnings": []}

    async def data_agent(state):
        assert "status_agent" in state["collaborative_artifacts"]
        assert state["handoffs"][0]["to_agent"] == "data_agent"
        return {"cards": [{"key": "posts", "value": 8}], "sources": ["metrics"], "warnings": [], "table": [], "coverage": {}}

    async def answer(*_args, **_kwargs):
        return "基于执行状态和运营数据生成建议。"

    monkeypatch.setattr(readonly, "run_status_agent", status_agent)
    monkeypatch.setattr(readonly, "run_data_agent", data_agent)
    monkeypatch.setattr(readonly, "_qwen_answer", answer)
    state = await readonly.execute_node(
        {
            "intent": "advice",
            "user_input": "给我运营建议",
            "mode": "auto",
            "legacy_handoff_trace": True,
        }
    )

    assert state["selected_agents"] == ["status_agent", "data_agent", "advice_synthesis_agent"]
    assert state["handoffs"][0]["from_agent"] == "status_agent"
    assert state["handoffs"][-1]["to_agent"] == "advice_synthesis_agent"
    assert state["result"]["answer"].startswith("基于执行状态")


@pytest.mark.asyncio
async def test_shared_state_advice_flow_does_not_emit_new_handoffs(monkeypatch) -> None:
    async def status_agent(_state):
        return {
            "cards": [], "sources": ["tasks"], "warnings": [], "task_scope": {},
            "error_groups": [], "role_filter": {}, "task_filter": {},
        }

    async def data_agent(_state):
        return {
            "cards": [], "sources": ["metrics"], "warnings": [], "table": [],
            "coverage": {}, "task_filter": {}, "role_filter": {},
        }

    async def answer(*_args, **_kwargs):
        return "基于共享状态汇总。"

    monkeypatch.setattr(readonly, "run_status_agent", status_agent)
    monkeypatch.setattr(readonly, "run_data_agent", data_agent)
    monkeypatch.setattr(readonly, "_qwen_answer", answer)

    state = await readonly.execute_node(
        {
            "intent": "advice",
            "user_input": "给我运营建议",
            "mode": "auto",
            "legacy_handoff_trace": False,
        }
    )

    assert state["handoffs"] == []
    assert set(state["collaborative_artifacts"]) == {"status_agent", "data_agent"}
    assert state["result"]["answer"] == "基于共享状态汇总。"
