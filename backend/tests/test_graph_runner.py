import pytest

from app.agent.runner import (
    MISSION_STATE_VERSION,
    build_operation_state,
    run_mission_graph,
)


def test_build_operation_state_has_safe_defaults():
    state = build_operation_state({"user_input": "查询数据"})
    assert state["communication_mode"] == "shared_state"
    assert state["legacy_handoff_trace"] is False
    assert state["graph_version"] == MISSION_STATE_VERSION
    assert state["artifacts"] == {}


async def test_run_mission_graph_stamps_version_and_route():
    state = await run_mission_graph({"user_input": "分析最近7天运营数据", "mode": "auto"})
    assert state["flow"] == "insight"
    assert state["graph_version"] == MISSION_STATE_VERSION
    assert state["shared_state_version"] == MISSION_STATE_VERSION
    assert state["legacy_handoff_trace"] is False
    assert state["route_trace"][-1]["node"] == "mission_runner"
    assert "supervisor_decision" in state["state_keys"]


async def test_business_runner_rejects_unknown_flow():
    from app.agent.runner import run_business_graph

    with pytest.raises(ValueError, match="Unsupported readonly business flow"):
        await run_business_graph("unknown", {})
