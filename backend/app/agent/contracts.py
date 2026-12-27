"""Typed contracts shared by the Supervisor and specialist agents."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field


class OperationState(TypedDict, total=False):
    run_id: str
    thread_id: str
    user_id: str
    user_input: str
    mode: str
    account_ids: list[str]
    role_id: str | None
    intent: str
    route: Literal["readonly", "action", "clarify"]
    # ``flow`` is the business flow selected by the top-level graph.  ``route``
    # remains for API compatibility with the first Supervisor version.
    flow: Literal["insight", "content", "task", "clarify"]
    current_phase: str
    shared_state_version: str
    state_keys: list[str]
    risk_level: Literal["read", "generate", "write_low", "write_high", "account"]
    selected_agents: list[str]
    capabilities: list[str]
    capability_tools: list[str]
    communication_mode: Literal["shared_state", "message_passing"]
    legacy_handoff_trace: bool
    task_plan: dict[str, Any]
    current_step: str
    artifacts: dict[str, Any]
    environment_status: dict[str, Any]
    approval_status: str
    execution_status: str
    verification_result: dict[str, Any]
    route_trace: list[dict[str, Any]]
    dependencies: list[dict[str, Any]]
    parallel_groups: list[list[str]]
    supervisor_decision: dict[str, Any]
    errors: list[dict[str, Any]]
    next_action: str
    route_confidence: float
    clarification_question: str
    graph_version: str


class SupervisorDecision(BaseModel):
    """Allow-listed routing decision; it never contains executable code."""

    intent: str = Field(default="unknown", min_length=1, max_length=80)
    route: Literal["readonly", "action", "clarify"] = "readonly"
    flow: Literal["insight", "content", "task", "clarify"] = "insight"
    selected_agents: list[str] = Field(default_factory=list, max_length=8)
    capabilities: list[str] = Field(default_factory=list, max_length=12)
    communication_mode: Literal["shared_state", "message_passing"] = "shared_state"
    legacy_handoff_trace: bool = False
    execution_steps: list[str] = Field(default_factory=list, max_length=12)
    parallel_groups: list[list[str]] = Field(default_factory=list, max_length=4)
    dependencies: list[dict[str, str]] = Field(default_factory=list, max_length=16)
    risk_level: Literal["read", "generate", "write_low", "write_high", "account"] = "read"
    approval_required: bool = False
    need_human_confirmation: bool = False
    next_step: str = "execute_readonly"
    reason: str = Field(default="", max_length=1000)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    clarification_question: str = Field(default="", max_length=500)
    graph_version: str = Field(default="supervisor-v2", max_length=40)


class AgentResult(BaseModel):
    """Common envelope for specialist output.

    Specialist payloads remain domain-specific, but every result now carries
    the same execution metadata.  This lets the orchestrator validate and
    observe agents without forcing all business cards/tables into one schema.
    """

    schema_version: str = Field(default="agent-result-v1", max_length=40)
    agent: str = Field(min_length=1, max_length=80)
    status: Literal["success", "partial", "failed"] = "success"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    warnings: list[str] = Field(default_factory=list, max_length=50)
    errors: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    sources: list[str] = Field(default_factory=list, max_length=50)


def normalize_agent_result(agent: str, result: Any) -> dict[str, Any]:
    """Attach a validated, non-invasive envelope to a specialist payload."""

    payload = dict(result) if isinstance(result, dict) else {"answer": str(result)}
    errors = list(payload.get("errors") or [])
    warnings = [str(item) for item in payload.get("warnings", []) if str(item)]
    status: Literal["success", "partial", "failed"] = "failed" if errors else "success"
    if warnings and status == "success":
        status = "partial"
    envelope = AgentResult(
        agent=agent,
        status=status,
        confidence=float(payload.get("confidence", 1.0) or 1.0),
        warnings=warnings,
        errors=errors,
        sources=[str(item) for item in payload.get("sources", []) if str(item)],
    ).model_dump()
    payload.setdefault("agent_result", envelope)
    return payload


class AgentHandoff(BaseModel):
    """Structured artifact transfer between cooperating agents."""

    from_agent: str = Field(min_length=1, max_length=80)
    to_agent: str = Field(min_length=1, max_length=80)
    handoff_type: str = Field(min_length=1, max_length=80)
    payload: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source_run_id: str = Field(default="", max_length=36)


class AgentPolicyError(RuntimeError):
    """Raised when a tool call violates the agent execution policy."""
