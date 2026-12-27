"""Business-flow subgraph boundaries used by the Mission Graph.

The handlers in ``readonly.py`` are mature and already covered by the
workbench regression suite.  These small subgraphs give them explicit
business names without duplicating database and model logic.  They are an
incremental extraction point: capabilities can move behind these boundaries
later while the API contract remains stable.
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.agent.readonly import ReadonlyAgentState, readonly_agent_graph


class BusinessGraphState(ReadonlyAgentState, total=False):
    flow: str
    subgraph: str


async def _run_readonly(state: BusinessGraphState) -> BusinessGraphState:
    result = await readonly_agent_graph.ainvoke(dict(state))
    return {**state, **result, "subgraph": str(state.get("subgraph") or "insight")}


async def _prepare_content(state: BusinessGraphState) -> BusinessGraphState:
    # Content requests use the existing content capability and remain read
    # only until an explicit task plan is confirmed through the Action API.
    return {**state, "mode": "content", "subgraph": "content"}


def build_insight_graph():
    graph = StateGraph(BusinessGraphState)
    graph.add_node("insight_capabilities", _run_readonly)
    graph.add_edge(START, "insight_capabilities")
    graph.add_edge("insight_capabilities", END)
    return graph.compile()


def build_content_graph():
    graph = StateGraph(BusinessGraphState)
    graph.add_node("content_scope", _prepare_content)
    graph.add_node("content_capabilities", _run_readonly)
    graph.add_edge(START, "content_scope")
    graph.add_edge("content_scope", "content_capabilities")
    graph.add_edge("content_capabilities", END)
    return graph.compile()


insight_graph = build_insight_graph()
content_graph = build_content_graph()
