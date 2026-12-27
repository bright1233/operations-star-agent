"""LangGraph flow for turning a natural-language request into a task draft.

The graph is planning-only. It may prepare a browser Profile, but it never
invokes a write tool. The API layer persists the resulting plan and waits for
the explicit confirmation endpoint before creating a task.
"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.actions import (
    ACTION_CREATE_TASK,
    ACTION_PAUSE_TASK,
    ACTION_RESUME_TASK,
    ActionDraft,
    ActionResolution,
    build_action_plan,
    compute_plan_hash,
    extract_action_draft,
    resolve_role_binding,
    resolve_timezone,
)
from app.agent.browser_graph import browser_environment_graph
from app.core.config import settings
from app.core.permissions import accessible_account_ids
from app.models import ManagedRole, User
from app.schemas import AgentActionPreviewRequest, AgentExecutionPlan
from app.services.browser_prepare import prepare_role_environment


class ActionGraphState(TypedDict, total=False):
    payload: AgentActionPreviewRequest
    session: AsyncSession
    user: User
    stream_queue: Any
    prepare_environment_fn: Any
    known_role_names: list[str]
    draft: ActionDraft
    resolution: ActionResolution
    timezone_name: str
    plan: AgentExecutionPlan
    environment: dict[str, Any]
    error_code: str
    message: str
    trace: list[dict[str, Any]]


async def _emit(state: ActionGraphState, event: str, data: dict[str, Any]) -> None:
    queue = state.get("stream_queue")
    if queue is not None:
        await queue.put({"event": event, "data": data})


def _trace(state: ActionGraphState, node: str, **fields: Any) -> list[dict[str, Any]]:
    return [*state.get("trace", []), {"node": node, "status": "completed", **fields}]


async def parse_request_node(state: ActionGraphState) -> ActionGraphState:
    payload = state["payload"]
    await _emit(state, "status", {"stage": "intent", "message": "正在识别任务类型"})
    allowed_accounts = await accessible_account_ids(state["session"], state["user"])
    roles = list(
        (
            await state["session"].scalars(
                select(ManagedRole)
                .where(
                    ManagedRole.account_id.is_not(None),
                    ManagedRole.account_id.in_(allowed_accounts) if allowed_accounts else False,
                )
                .order_by(ManagedRole.name)
            )
        ).all()
    )
    known_names = [role.name for role in roles]
    draft = await extract_action_draft(payload.message, known_names)
    return {
        **state,
        "known_role_names": known_names,
        "draft": draft,
        "trace": _trace(state, "parse_request", parser=draft.parser, action=draft.action, task_type=draft.task_type),
    }


async def resolve_bindings_node(state: ActionGraphState) -> ActionGraphState:
    draft = state["draft"]
    is_control = draft.action in {ACTION_PAUSE_TASK, ACTION_RESUME_TASK}
    if not is_control:
        await _emit(state, "status", {"stage": "role", "message": "正在解析角色地区"})
    resolution = ActionResolution() if is_control else await resolve_role_binding(state["session"], draft, state["user"])
    timezone_name = resolve_timezone(draft, resolution)
    return {
        **state,
        "resolution": resolution,
        "timezone_name": timezone_name,
        "trace": _trace(
            state,
            "resolve_role_and_region",
            role_id=resolution.role_id,
            account_id=resolution.account_id,
            timezone=timezone_name,
            error_code=resolution.error_code,
        ),
    }


async def build_plan_node(state: ActionGraphState) -> ActionGraphState:
    payload = state["payload"]
    plan = build_action_plan(state["draft"], state["resolution"], state["timezone_name"])
    if payload.dry_run is not None:
        plan.dry_run = bool(payload.dry_run)
        plan.plan_hash = compute_plan_hash(plan)
    return {
        **state,
        "plan": plan,
        "trace": _trace(state, "build_plan", plan_hash=plan.plan_hash, missing_fields=list(plan.missing_fields)),
    }


async def prepare_environment_node(state: ActionGraphState) -> ActionGraphState:
    payload = state["payload"]
    plan = state["plan"]
    environment: dict[str, Any] = {}
    browser_trace: list[dict[str, Any]] = []
    if plan.action == ACTION_CREATE_TASK and plan.role_id and (
        payload.prepare_environment or settings.agent_actions_prepare_environment
    ):
        await _emit(state, "status", {"stage": "environment", "message": "正在检查浏览器环境"})
        browser_state = await browser_environment_graph.ainvoke(
            {
                "session": state["session"],
                "user": state["user"],
                "role_id": plan.role_id,
                "prepare_environment_fn": state.get("prepare_environment_fn") or prepare_role_environment,
            }
        )
        environment = dict(browser_state.get("result") or {})
        browser_trace = list(browser_state.get("trace") or [])
        await _emit(
            state,
            "environment",
            {
                **environment,
                "notice": "已自动打开浏览器环境，尚未执行任何发布操作。"
                if environment.get("ready")
                else None,
            },
        )
        plan.environment_check = environment
        if not environment.get("ready"):
            plan.missing_fields = [*plan.missing_fields, "browser_environment"]
            plan.plan_hash = compute_plan_hash(plan)
    return {
        **state,
        "plan": plan,
        "environment": environment,
        "trace": _trace(
            state,
            "prepare_browser_environment",
            ready=bool(environment.get("ready")) if environment else None,
            error_code=environment.get("error_code", "") if environment else "",
            browser_graph_trace=browser_trace,
        ),
    }


async def validate_plan_node(state: ActionGraphState) -> ActionGraphState:
    draft = state["draft"]
    resolution = state["resolution"]
    plan = state["plan"]
    environment = state.get("environment", {})
    error_code = ""
    message = ""
    if draft.action not in {ACTION_PAUSE_TASK, ACTION_RESUME_TASK} and resolution.error_code:
        error_code = resolution.error_code
        message = resolution.message
    elif plan.action == ACTION_CREATE_TASK and environment and not environment.get("ready"):
        error_code = str(environment.get("error_code") or "BROWSER_ENVIRONMENT_NOT_READY")
        message = str(environment.get("message") or "浏览器环境未就绪，请先修复环境后重新生成方案。")
    elif plan.action == ACTION_CREATE_TASK and not draft.task_type:
        error_code = "TASK_TYPE_UNSUPPORTED"
        message = "未识别到支持的任务类型，请说明发帖、回复或浏览互动。"
    elif plan.missing_fields:
        error_code = "MISSING_FIELDS"
        message = "方案缺少必要信息：" + "、".join(plan.missing_fields)
    return {
        **state,
        "error_code": error_code,
        "message": message,
        "trace": _trace(state, "validate_plan", error_code=error_code, missing_fields=list(plan.missing_fields)),
    }


def build_action_graph():
    graph = StateGraph(ActionGraphState)
    graph.add_node("parse_request", parse_request_node)
    graph.add_node("resolve_role_and_region", resolve_bindings_node)
    graph.add_node("build_plan", build_plan_node)
    graph.add_node("prepare_browser_environment", prepare_environment_node)
    graph.add_node("validate_plan", validate_plan_node)
    graph.add_edge(START, "parse_request")
    graph.add_edge("parse_request", "resolve_role_and_region")
    graph.add_edge("resolve_role_and_region", "build_plan")
    graph.add_edge("build_plan", "prepare_browser_environment")
    graph.add_edge("prepare_browser_environment", "validate_plan")
    graph.add_edge("validate_plan", END)
    return graph.compile()


action_preview_graph = build_action_graph()
