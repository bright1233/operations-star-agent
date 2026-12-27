from typing import Any

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from app.agent.model import ModelClientError, get_structured_model_client
from app.agent.state import AgentState
from app.schemas import AgentExecutionPlan
from app.tools.registry import TOOL_REGISTRY


def parse_request(state: AgentState) -> AgentState:
    text = state.get("user_input", "").strip()
    lowered = text.lower()
    # Check analysis intents before write intents; "competitor posts" contains "post".
    analysis_requested = any(word in lowered for word in ("分析", "analysis", "analyze", "表现", "performance"))
    if any(word in lowered for word in ("竞品", "competitor", "竞争对手")):
        intent = "competitor_analysis"
        tool = "x.competitor.analyze"
        risk = "read"
    elif analysis_requested and any(word in lowered for word in ("主贴", "main post", "content performance")):
        intent = "main_post_analysis"
        tool = "x.main_post.analyze"
        risk = "read"
    elif analysis_requested and any(word in lowered for word in ("回复", "评论", "reply")):
        intent = "reply_analysis"
        tool = "x.reply.analyze"
        risk = "read"
    elif analysis_requested and any(word in lowered for word in ("互动", "engagement", "点赞")):
        intent = "engagement_analysis"
        tool = "x.engagement.analyze"
        risk = "read"
    elif any(word in lowered for word in ("浏览互动", "自动互动", "timeline", "like posts", "点赞互动", "点赞")):
        intent = "engagement"
        tool = "x.engagement.run"
        risk = "write_high"
    elif any(word in lowered for word in ("发帖", "发布", "create post")) or lowered.endswith(" post"):
        intent = "post"
        tool = "x.post.generate"
        risk = "write_high"
    elif any(word in lowered for word in ("回复", "评论", "reply")):
        intent = "reply"
        tool = "x.reply.draft"
        risk = "write_high"
    else:
        intent = "unknown"
        tool = ""
        risk = "read"
    return {
        **state,
        "intent": intent,
        "selected_tools": [tool] if tool in TOOL_REGISTRY else [],
        "risk_level": risk,
        "approval_required": risk in {"write_low", "write_high", "account"},
    }


def build_plan(state: AgentState) -> AgentState:
    model_error = ""
    model_plan = None
    try:
        model_plan = get_structured_model_client().plan(
            user_input=state.get("user_input", ""), account_ids=state.get("account_ids", [])
        )
    except ModelClientError as exc:
        # The deterministic parser remains the safe fallback when a provider is unavailable.
        model_error = str(exc)[:500]

    if model_plan is not None:
        selected_tools = [name for name in model_plan.selected_tools if name in TOOL_REGISTRY]
        risk = model_plan.risk_level
        approval = model_plan.approval_required or risk in {"write_low", "write_high", "account"}
        authorized_accounts = set(state.get("account_ids", []))
        model_accounts = set(model_plan.target_accounts)
        if model_accounts - authorized_accounts:
            model_plan = None
            model_error = "Model selected an account outside the authorized account scope"
        else:
            plan: dict[str, Any] = {
                "intent": model_plan.intent,
                "tools": selected_tools,
                "target_accounts": model_plan.target_accounts or state.get("account_ids", []),
                "parameters": model_plan.parameters,
                "steps": model_plan.steps,
                "reason": model_plan.reason,
                "dry_run": True,
                "approval_required": approval,
                "planner": "llm",
            }
            return {
                **state,
                "intent": model_plan.intent,
                "selected_tools": selected_tools,
                "risk_level": risk,
                "approval_required": approval,
                "plan": plan,
                "errors": ([{"code": "MODEL_PLAN_FAILED", "message": model_error}] if model_error else []),
            }

    tools = state.get("selected_tools", [])
    plan: dict[str, Any] = {
        "intent": state.get("intent", "unknown"),
        "tools": tools,
        "target_accounts": state.get("account_ids", []),
        "dry_run": True,
        "approval_required": state.get("approval_required", False),
        "planner": "rules",
    }
    return {
        **state,
        "plan": plan,
        "errors": ([{"code": "MODEL_PLAN_FAILED", "message": model_error}] if model_error else []),
    }


def validate_plan(state: AgentState) -> AgentState:
    """Validate the final plan again after model/rules planning."""
    errors = list(state.get("errors", []))
    raw_plan = state.get("plan", {})
    try:
        plan = AgentExecutionPlan.model_validate(raw_plan)
    except ValidationError:
        errors.append({"code": "PLAN_INVALID", "message": "Generated plan does not match the required schema"})
        plan = AgentExecutionPlan()
    authorized = {str(account_id) for account_id in state.get("account_ids", [])}
    targets = {str(account_id) for account_id in plan.target_accounts}
    if targets - authorized:
        errors.append({"code": "ACCOUNT_SCOPE_INVALID", "message": "Plan selected an unauthorized account"})
        plan.target_accounts = sorted(authorized)
    unknown = [name for name in plan.tools if name not in TOOL_REGISTRY]
    if unknown:
        errors.append({"code": "TOOL_NOT_REGISTERED", "message": ", ".join(unknown)})
        plan.tools = [name for name in plan.tools if name in TOOL_REGISTRY]
    risk_rank = {"read": 0, "generate": 1, "write_low": 2, "write_high": 3, "account": 4}
    actual_rank = max((risk_rank.get(TOOL_REGISTRY[name].risk_level, 0) for name in plan.tools), default=0)
    declared_rank = risk_rank.get(state.get("risk_level", "read"), 0)
    state_risk = next(name for name, rank in risk_rank.items() if rank == max(actual_rank, declared_rank))
    if actual_rank >= risk_rank["write_low"]:
        plan.approval_required = True
        plan.dry_run = True
    if not plan.tools and plan.intent != "unknown":
        errors.append({"code": "PLAN_NO_TOOL", "message": "No registered tool was selected"})
    return {
        **state,
        "plan": plan.model_dump(),
        "selected_tools": plan.tools,
        "risk_level": state_risk,
        "approval_required": plan.approval_required,
        "errors": errors,
    }


def summarize(state: AgentState) -> AgentState:
    if state.get("intent") == "unknown":
        response = "未识别到可执行的运营意图，请说明要分析、生成内容还是创建任务。"
    elif state.get("errors"):
        response = "计划需要人工检查或修改后才能继续执行。"
    elif state.get("approval_required"):
        response = "已生成执行计划。该任务涉及真实运营动作，必须在审核中心确认后执行。"
    else:
        response = "已生成只读分析计划，可以继续执行。"
    return {**state, "final_response": response}


def build_graph():
    graph = StateGraph(AgentState)
    graph.add_node("parse_request", parse_request)
    graph.add_node("build_plan", build_plan)
    graph.add_node("validate_plan", validate_plan)
    graph.add_node("summarize", summarize)
    graph.add_edge(START, "parse_request")
    graph.add_edge("parse_request", "build_plan")
    graph.add_edge("build_plan", "validate_plan")
    graph.add_edge("validate_plan", "summarize")
    graph.add_edge("summarize", END)
    return graph.compile()


agent_graph = build_graph()
