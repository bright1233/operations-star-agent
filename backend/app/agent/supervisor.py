"""LangGraph Supervisor routing between read-only assistance and task actions."""

from __future__ import annotations

import re
from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agent.capabilities import capabilities_for_intent, tools_for_capabilities
from app.agent.contracts import OperationState, SupervisorDecision
from app.agent.registry import registered_agents
from app.core.metrics import AGENT_ROUTES

_WRITE_WORDS = (
    "创建任务", "新建任务", "新增任务", "安排任务", "暂停任务", "恢复任务", "继续任务",
    "取消任务", "删除任务", "执行任务", "运行任务", "发布帖子", "发布推文", "发布内容",
    "创建发帖", "自动发帖", "自动回复", "浏览互动", "点赞互动", "create task", "pause task",
    "resume task", "publish post", "schedule a post", "post this", "reply to",
)
_OPERATION_WORDS = ("发帖", "发一条", "发个", "发布", "推文", "回复", "评论", "浏览互动", "自动互动", "点赞", "post", "publish", "reply", "engagement")
_SCHEDULE_WORDS = ("每天", "每日", "每周", "每隔", "明天", "今天", "今晚", "下周", "上午", "下午", "晚上", "定时", "定期", "安排", "创建", "新建", "执行", "立即", "现在", "自动", "帮我", "请帮我", "schedule", "daily", "weekly", "tomorrow", "at ")
_READ_WORDS = ("查询", "查看", "分析", "统计", "多少", "状态", "情况", "趋势", "表现", "原因", "为什么", "如何", "怎么", "是什么", "介绍", "对比", "报告", "query", "analyze", "status", "performance", "what is", "how do")


def _flow_for_intent(intent: str) -> str:
    """Map the compatibility intent to a business subgraph.

    The current readonly implementation still exposes several specialist names.
    The top-level graph uses the smaller business vocabulary while preserving
    those names in ``selected_agents`` for existing clients and audit records.
    """
    if intent == "content":
        return "content"
    return "insight"


def is_task_action_request(text: str) -> bool:
    """Distinguish task mutations from read-only questions in automatic mode."""
    value = re.sub(r"\s+", "", str(text or "").lower())
    if not value:
        return False
    task_control = any(word in value for word in ("暂停", "停一下", "恢复", "继续", "pause", "resume"))
    if task_control and any(word in value for word in ("任务", "task")):
        return True
    asks_for_read = any(word in value for word in _READ_WORDS)
    explicit_schedule = any(
        word.replace(" ", "") in value
        for word in ("每天", "每周", "每隔", "定时", "定期", "明天", "今天", "今晚", "下周", "上午", "下午", "晚上", "schedule", "daily", "weekly", "tomorrow", "at ")
    )
    explicit_write_phrase = any(word.replace(" ", "") in value for word in _WRITE_WORDS)
    imperative = any(
        word.replace(" ", "") in value
        for word in ("帮我", "请", "安排", "立即", "现在", "自动", "schedule", "daily", "weekly")
    )
    mutation_target = any(
        word in value for word in ("发布帖子", "发布推文", "发帖", "回复", "评论", "点赞", "创建任务", "新建任务", "安排任务", "执行任务", "运行任务", "publish", "reply")
    )
    # “帮我分析发布数据” is a read request: words such as 发布/回复 can
    # describe the data being analysed.  A read request is promoted to an
    # action only when it contains an explicit schedule/control/write phrase.
    if asks_for_read and not (
        task_control or explicit_schedule or (explicit_write_phrase and imperative and mutation_target)
    ):
        return False
    if explicit_write_phrase and not asks_for_read:
        return True
    has_operation = any(word in value for word in _OPERATION_WORDS)
    has_schedule_or_command = any(word.replace(" ", "") in value for word in _SCHEDULE_WORDS)
    return has_operation and has_schedule_or_command and (not asks_for_read or (imperative and mutation_target))


def _decision(state: OperationState) -> SupervisorDecision:
    mode = str(state.get("mode") or "auto")
    request = str(state.get("user_input") or "")
    if mode == "action" or is_task_action_request(request):
        normalized = re.sub(r"\s+", "", request.lower())
        is_control = any(word in normalized for word in ("暂停", "停一下", "恢复", "继续", "pause", "resume"))
        selected_agents = ["task_control_agent"] if is_control else ["task_planning_agent", "browser_environment_agent"]
        execution_steps = (
            ["parse_task_reference", "check_permission_and_status", "request_confirmation"]
            if is_control
            else ["parse_request", "resolve_role_and_region", "prepare_browser_environment", "request_confirmation"]
        )
        return SupervisorDecision(
            intent="task_action",
            route="action",
            flow="task",
            capabilities=capabilities_for_intent("task_action"),
            selected_agents=selected_agents,
            execution_steps=execution_steps,
            risk_level="write_high",
            approval_required=True,
            need_human_confirmation=True,
            next_step="task_action_preview",
            reason="请求包含任务创建或状态变更，需要先生成草案并等待用户确认。",
            confidence=0.98,
        )
    if not request.strip():
        return SupervisorDecision(
            intent="clarify",
            route="clarify",
            flow="clarify",
            capabilities=[],
            next_step="ask_for_request",
            reason="请求内容为空。",
            confidence=1.0,
            clarification_question="请说明要查询数据、分析运营情况、获取建议，还是创建/操作任务。",
        )
    lowered = request.lower()
    dependencies: list[dict[str, str]] = []
    parallel_groups: list[list[str]] = []
    confidence = 0.78
    if any(word in lowered for word in ("竞品", "competitor")):
        agents = ["analysis_agent"]
        intent = "competitor_analysis"
        confidence = 0.96
    elif any(word in lowered for word in ("分析", "趋势", "表现", "分析", "analyze", "performance")):
        agents = ["analysis_agent"]
        intent = "operations_analysis"
        confidence = 0.92
    elif any(word in lowered for word in ("建议", "策略", "优化", "recommend", "strategy")):
        agents = ["status_agent", "data_agent"]
        if any(word in lowered for word in ("素材", "内容", "图片", "视频", "content", "media")):
            agents.append("content_agent")
        if any(word in lowered for word in ("分析", "趋势", "表现", "竞品", "analysis", "trend", "performance")):
            agents.append("analysis_agent")
        agents.append("advice_synthesis_agent")
        intent = "operations_advice"
        dependencies.extend(
            {"from_agent": source, "to_agent": "advice_synthesis_agent"}
            for source in agents
            if source != "advice_synthesis_agent"
        )
        dependencies.append({"from_agent": "status_agent", "to_agent": "data_agent"})
        if "content_agent" in agents and "analysis_agent" in agents:
            dependencies.append({"from_agent": "data_agent", "to_agent": "content_agent"})
            dependencies.append({"from_agent": "data_agent", "to_agent": "analysis_agent"})
            parallel_groups.append(["content_agent", "analysis_agent"])
        confidence = 0.94
    elif any(word in lowered for word in ("素材", "内容库", "文案记录", "可用视频", "图片素材", "media", "asset")):
        agents = ["content_agent"]
        intent = "content"
        confidence = 0.90
    elif any(word in lowered for word in ("状态", "健康", "浏览器", "worker", "redis", "任务", "status", "health")):
        agents = ["status_agent"]
        intent = "system_status"
        confidence = 0.94
    elif any(word in lowered for word in ("数据", "指标", "统计", "总览", "账号", "账户", "metrics", "query", "data")):
        agents = ["data_agent"]
        intent = "operations_query"
        confidence = 0.91
    else:
        agents = ["conversation_agent"]
        intent = "conversation"
        confidence = 0.64
    agents = registered_agents(agents)
    capabilities = capabilities_for_intent(
        intent,
        mentions_content=any(word in lowered for word in ("素材", "内容", "文案", "图片", "视频", "content", "copy")),
    )
    return SupervisorDecision(
        intent=intent,
        route="readonly",
        flow=_flow_for_intent(intent),
        capabilities=capabilities,
        selected_agents=agents,
        execution_steps=agents,
        parallel_groups=parallel_groups,
        dependencies=dependencies,
        risk_level="read",
        next_step="readonly_agent_graph",
        reason="只读运营请求交由对应专项智能体处理。",
        confidence=confidence,
        clarification_question=(
            "如果需要执行任务，请补充角色、时间和任务类型。"
            if confidence < 0.7
            else ""
        ),
    )


def _route_request(state: OperationState) -> OperationState:
    decision = _decision(state)
    AGENT_ROUTES.labels(route=decision.route, intent=decision.intent).inc()
    route_event: dict[str, Any] = {
        "node": "supervisor",
        "intent": decision.intent,
        "route": decision.route,
        "flow": decision.flow,
        "capabilities": decision.capabilities,
        "capability_tools": tools_for_capabilities(decision.capabilities),
        "communication_mode": decision.communication_mode,
        "legacy_handoff_trace": decision.legacy_handoff_trace,
        "current_phase": "route",
        "shared_state_version": "mission-v1",
        "state_keys": ["intent", "flow", "selected_agents", "artifacts", "task_plan", "approval_status"],
        "agents": decision.selected_agents,
        "next_step": decision.next_step,
    }
    return {
        **state,
        "intent": decision.intent,
        "route": decision.route,
        "flow": decision.flow,
        "current_phase": "route",
        "shared_state_version": "mission-v1",
        "state_keys": ["intent", "flow", "selected_agents", "artifacts", "task_plan", "approval_status"],
        "selected_agents": decision.selected_agents,
        "capabilities": decision.capabilities,
        "capability_tools": tools_for_capabilities(decision.capabilities),
        "communication_mode": decision.communication_mode,
        "legacy_handoff_trace": decision.legacy_handoff_trace,
        "parallel_groups": decision.parallel_groups,
        "dependencies": decision.dependencies,
        "risk_level": decision.risk_level,
        "approval_required": decision.approval_required,
        "next_action": decision.next_step,
        "route_confidence": decision.confidence,
        "clarification_question": decision.clarification_question,
        "graph_version": decision.graph_version,
        "route_trace": [*state.get("route_trace", []), route_event],
        "supervisor_decision": decision.model_dump(),
    }


def _route_label(state: OperationState) -> str:
    return str(state.get("route") or "readonly")


def _action_route(state: OperationState) -> OperationState:
    return {**state, "current_step": "task_action_preview"}


def _readonly_route(state: OperationState) -> OperationState:
    return {**state, "current_step": "readonly_agent_graph"}


def _clarify_route(state: OperationState) -> OperationState:
    return {**state, "current_step": "ask_for_request"}


def build_supervisor_graph():
    graph = StateGraph(OperationState)
    graph.add_node("supervisor", _route_request)
    graph.add_node("action_route", _action_route)
    graph.add_node("readonly_route", _readonly_route)
    graph.add_node("clarify_route", _clarify_route)
    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges(
        "supervisor",
        _route_label,
        {"action": "action_route", "readonly": "readonly_route", "clarify": "clarify_route"},
    )
    graph.add_edge("action_route", END)
    graph.add_edge("readonly_route", END)
    graph.add_edge("clarify_route", END)
    return graph.compile()


supervisor_graph = build_supervisor_graph()
