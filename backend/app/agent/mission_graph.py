"""Top-level business-flow graph for the operations workbench.

This graph is deliberately small.  It owns the single routing decision and
hands the request to a business subgraph boundary.  The existing API keeps
responsibility for persistence, SSE and the confirmation endpoint; the graph
does not create tasks or execute browser tools.

``route`` is retained in the state for compatibility with the first version
of the Supervisor.  ``flow`` is the new vocabulary used by the workbench:
``insight``, ``content``, ``task`` and ``clarify``.
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.agent.contracts import OperationState
from app.agent.supervisor import supervisor_graph


def _phase_node(phase: str, next_action: str):
    def node(state: OperationState) -> OperationState:
        return {
            **state,
            "current_phase": phase,
            "current_step": next_action,
            "next_action": next_action,
        }

    return node


async def _route_node(state: OperationState) -> OperationState:
    """Run the allow-listed Supervisor exactly once for this request."""
    routed = await supervisor_graph.ainvoke(state)
    return {
        **state,
        **routed,
        "current_phase": "route",
        "shared_state_version": "mission-v1",
    }


def _flow_label(state: OperationState) -> str:
    flow = str(state.get("flow") or "")
    if flow in {"insight", "content", "task", "clarify"}:
        return flow
    route = str(state.get("route") or "readonly")
    return {"action": "task", "clarify": "clarify"}.get(route, "insight")


def build_mission_graph():
    graph = StateGraph(OperationState)
    graph.add_node("supervisor", _route_node)
    graph.add_node("insight_route", _phase_node("insight", "execute_insight"))
    graph.add_node("content_route", _phase_node("content", "execute_content"))
    graph.add_node("task_route", _phase_node("task", "task_action_preview"))
    graph.add_node("clarify_route", _phase_node("clarify", "ask_for_request"))
    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges(
        "supervisor",
        _flow_label,
        {
            "insight": "insight_route",
            "content": "content_route",
            "task": "task_route",
            "clarify": "clarify_route",
        },
    )
    for node in ("insight_route", "content_route", "task_route", "clarify_route"):
        graph.add_edge(node, END)
    return graph.compile()


mission_graph = build_mission_graph()

