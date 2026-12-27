"""LangGraph subgraph for preparing a role's browser environment.

The BitBrowser and Selenium calls remain deterministic services.  This graph
owns the state transition and normalizes the result for the Action Graph.
"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.services.browser_prepare import BrowserPrepareResult, prepare_role_environment

BROWSER_GRAPH_VERSION = "browser-graph-v1"


class BrowserEnvironmentState(TypedDict, total=False):
    session: AsyncSession
    user: User
    role_id: str
    prepare_environment_fn: Any
    result: dict[str, Any]
    trace: list[dict[str, Any]]


async def prepare_node(state: BrowserEnvironmentState) -> BrowserEnvironmentState:
    prepare_fn = state.get("prepare_environment_fn") or prepare_role_environment
    result = await prepare_fn(
        state["session"],
        role_id=state["role_id"],
        user=state["user"],
    )
    if isinstance(result, BrowserPrepareResult):
        payload = result.model_dump()
    elif isinstance(result, dict):
        payload = dict(result)
    else:
        payload = {"ready": False, "error_code": "BROWSER_RESULT_INVALID", "message": str(result)}
    return {
        **state,
        "result": payload,
        "trace": [
            *state.get("trace", []),
            {
                "node": "prepare_browser_environment",
                "status": "completed",
                "ready": bool(payload.get("ready")),
                "attempts": int(payload.get("attempts", 0) or 0),
                "error_code": str(payload.get("error_code") or ""),
            },
        ],
    }


async def classify_node(state: BrowserEnvironmentState) -> BrowserEnvironmentState:
    payload = dict(state.get("result") or {})
    payload["graph_version"] = BROWSER_GRAPH_VERSION
    payload["status"] = "ready" if payload.get("ready") else "failed"
    return {
        **state,
        "result": payload,
        "trace": [
            *state.get("trace", []),
            {
                "node": "classify_browser_result",
                "status": "completed",
                "result": payload["status"],
                "error_code": str(payload.get("error_code") or ""),
            },
        ],
    }


def build_browser_environment_graph():
    graph = StateGraph(BrowserEnvironmentState)
    graph.add_node("prepare_browser_environment", prepare_node)
    graph.add_node("classify_browser_result", classify_node)
    graph.add_edge(START, "prepare_browser_environment")
    graph.add_edge("prepare_browser_environment", "classify_browser_result")
    graph.add_edge("classify_browser_result", END)
    return graph.compile()


browser_environment_graph = build_browser_environment_graph()
