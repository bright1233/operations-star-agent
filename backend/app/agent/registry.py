"""Allow-listed specialist registry used by Supervisor and execution graphs.

The registry is deliberately metadata-only. It describes what an Agent can do
and how it may be scheduled; it never contains executable code supplied by a
model. Runtime handlers stay in ``readonly.py`` or the action graph.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentSpec:
    name: str
    description: str
    route: str
    risk_level: str = "read"
    dependencies: tuple[str, ...] = ()
    can_run_parallel: bool = False
    requires_confirmation: bool = False


AGENT_REGISTRY: dict[str, AgentSpec] = {
    "conversation_agent": AgentSpec("conversation_agent", "处理通用对话和澄清", "readonly"),
    "status_agent": AgentSpec("status_agent", "查询任务、账号和浏览器状态", "readonly", can_run_parallel=True),
    "data_agent": AgentSpec("data_agent", "查询运营指标和结构化数据", "readonly", can_run_parallel=True),
    "content_agent": AgentSpec("content_agent", "查询素材和内容信息", "readonly", can_run_parallel=True),
    "analysis_agent": AgentSpec("analysis_agent", "分析运营、互动和竞品数据", "readonly", can_run_parallel=True),
    "advice_synthesis_agent": AgentSpec(
        "advice_synthesis_agent",
        "综合事实证据生成运营建议",
        "readonly",
        dependencies=("status_agent", "data_agent"),
    ),
    "task_planning_agent": AgentSpec(
        "task_planning_agent",
        "解析自然语言并生成任务草案",
        "action",
        risk_level="write_high",
        requires_confirmation=True,
    ),
    "browser_environment_agent": AgentSpec(
        "browser_environment_agent",
        "准备并检查浏览器 Profile 和 CDP",
        "action",
        risk_level="write_high",
        dependencies=("task_planning_agent",),
        requires_confirmation=True,
    ),
    "task_control_agent": AgentSpec(
        "task_control_agent",
        "暂停、恢复和检查任务状态",
        "action",
        risk_level="write_high",
        requires_confirmation=True,
    ),
}


def get_agent_spec(name: str) -> AgentSpec | None:
    return AGENT_REGISTRY.get(str(name or "").strip())


def registered_agents(names: list[str]) -> list[str]:
    """Keep only allow-listed Agent names while preserving route order."""
    return [name for name in names if name in AGENT_REGISTRY]
