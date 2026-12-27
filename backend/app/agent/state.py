from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    thread_id: str
    run_id: str
    conversation_id: str
    user_id: str
    account_ids: list[str]
    user_input: str
    conversation_summary: str
    entities: dict[str, Any]
    intent: str
    plan: dict[str, Any]
    selected_tools: list[str]
    tool_results: list[dict[str, Any]]
    risk_level: str
    approval_required: bool
    approval_id: str | None
    task_id: str | None
    task_ids: list[str]
    final_response: str
    errors: list[dict[str, Any]]
    mode: str
    route: str
    route_trace: list[dict[str, Any]]
    selected_agents: list[str]
    dependencies: list[dict[str, Any]]
    parallel_groups: list[list[str]]
    approval_status: str
    execution_status: str
    environment_status: dict[str, Any]
    artifacts: dict[str, Any]
    verification_result: dict[str, Any]
    next_action: str
    supervisor_decision: dict[str, Any]
    route_confidence: float
    clarification_question: str
    graph_version: str
