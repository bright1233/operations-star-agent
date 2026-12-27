"""Unified execution boundary for the Mission Graph.

The API still owns persistence, SSE and external side effects, while this
module owns the contract around invoking the graph.  Keeping that boundary in
one place prevents different API endpoints from silently constructing slightly
different operation states or invoking the Supervisor more than once.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from app.agent.business_graphs import content_graph, insight_graph
from app.agent.contracts import OperationState
from app.agent.mission_graph import mission_graph
from app.agent.task_planning_graph import task_planning_graph

MISSION_STATE_VERSION = "mission-v2"
_FLOWS = {"insight", "content", "task", "clarify"}
_COMMUNICATION_MODES = {"shared_state", "message_passing"}


def build_operation_state(payload: Mapping[str, Any]) -> OperationState:
    """Build a predictable, versioned state before entering LangGraph.

    Defaults are deliberately explicit.  This makes direct callers (tests,
    CLI tools and compatibility endpoints) behave the same as the auto API.
    """

    state: dict[str, Any] = dict(payload)
    state.setdefault("mode", "auto")
    state.setdefault("route_trace", [])
    state.setdefault("selected_agents", [])
    state.setdefault("capabilities", [])
    state.setdefault("capability_tools", [])
    state.setdefault("artifacts", {})
    state.setdefault("errors", [])
    state.setdefault("dependencies", [])
    state.setdefault("parallel_groups", [])
    state.setdefault("communication_mode", "shared_state")
    state.setdefault("legacy_handoff_trace", False)
    state.setdefault("graph_version", MISSION_STATE_VERSION)
    state.setdefault("shared_state_version", MISSION_STATE_VERSION)
    state.setdefault("current_phase", "created")
    state.setdefault("state_keys", [])
    if state["communication_mode"] not in _COMMUNICATION_MODES:
        state["communication_mode"] = "shared_state"
    return state  # type: ignore[return-value]


def _validate_result(state: Mapping[str, Any]) -> None:
    flow = str(state.get("flow") or "")
    if flow not in _FLOWS:
        raise ValueError(f"Mission Graph returned an unsupported flow: {flow or '<empty>'}")
    if state.get("legacy_handoff_trace") is not False:
        raise ValueError("New Mission Graph runs must use shared Graph State")


async def run_mission_graph(payload: Mapping[str, Any]) -> OperationState:
    """Invoke the Mission Graph exactly once and stamp a route event.

    Business subgraphs are intentionally invoked by the API after this
    function returns.  The runner does not persist data or execute tools.
    """

    initial = build_operation_state(payload)
    result = await mission_graph.ainvoke(initial)
    _validate_result(result)
    route_trace = list(result.get("route_trace") or [])
    route_trace.append(
        {
            "node": "mission_runner",
            "status": "completed",
            "flow": result.get("flow"),
            "graph_version": MISSION_STATE_VERSION,
            "at": datetime.now(UTC).isoformat(),
        }
    )
    result = {
        **result,
        "graph_version": MISSION_STATE_VERSION,
        "shared_state_version": MISSION_STATE_VERSION,
        "route_trace": route_trace,
        "state_keys": sorted(str(key) for key in result),
    }
    return result  # type: ignore[return-value]


async def run_business_graph(flow: str, state: Mapping[str, Any]) -> dict[str, Any]:
    """Run exactly one allow-listed business subgraph for a routed state."""

    graph = content_graph if flow == "content" else insight_graph if flow == "insight" else None
    if graph is None:
        raise ValueError(f"Unsupported readonly business flow: {flow}")
    return dict(await graph.ainvoke(dict(state)))


async def run_task_planning_graph(state: Mapping[str, Any]) -> dict[str, Any]:
    """Run the planning-only graph; this boundary never executes write tools."""

    return dict(await task_planning_graph.ainvoke(dict(state)))
