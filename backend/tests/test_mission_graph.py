import pytest

from app.agent.mission_graph import mission_graph


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "route", "flow", "capability"),
    [
        ("查询账号数据总览", "readonly", "insight", "insight.metrics"),
        ("查询可用视频素材", "readonly", "content", "content.library"),
        ("今天下午5点发一条视频", "action", "task", "task.parse"),
        ("", "clarify", "clarify", None),
    ],
)
async def test_mission_graph_routes_to_allowlisted_business_flow(
    message: str,
    route: str,
    flow: str,
    capability: str | None,
) -> None:
    state = await mission_graph.ainvoke(
        {"user_input": message, "mode": "auto", "route_trace": []}
    )

    assert state["route"] == route
    assert state["flow"] == flow
    assert state["current_phase"] == flow
    assert state["communication_mode"] == "shared_state"
    assert state["shared_state_version"] == "mission-v1"
    assert state["legacy_handoff_trace"] is False
    if capability:
        assert capability in state["capabilities"]
    else:
        assert state["capabilities"] == []

