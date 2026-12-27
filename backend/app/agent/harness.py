"""Central policy checks applied between agents and registered tools."""

from __future__ import annotations

from dataclasses import dataclass

from app.agent.contracts import AgentPolicyError
from app.core.metrics import HARNESS_DECISIONS
from app.tools.registry import TOOL_REGISTRY

WRITE_RISKS = frozenset({"write_low", "write_high", "account"})


@dataclass(frozen=True)
class ToolCallPolicy:
    tool_name: str
    account_ids: tuple[str, ...]
    dry_run: bool
    approved: bool
    external_execution_enabled: bool
    permissions: tuple[str, ...] | None = None
    request_id: str = ""
    environment_ready: bool | None = None
    policy_version: str = "harness-v2"


@dataclass(frozen=True)
class HarnessDecision:
    """Auditable result of the deterministic Harness policy evaluation."""

    allowed: bool
    tool_name: str
    risk_level: str
    policy_version: str
    checks: tuple[str, ...]
    reason: str = ""


def evaluate_tool_call(policy: ToolCallPolicy) -> HarnessDecision:
    """Evaluate every execution gate and return a structured decision."""

    definition = TOOL_REGISTRY.get(policy.tool_name)
    checks: list[str] = ["registry"]
    if definition is None:
        raise AgentPolicyError(f"Tool is not registered: {policy.tool_name}")
    if not policy.external_execution_enabled:
        raise AgentPolicyError(f"External execution is disabled for {policy.tool_name}")
    checks.append("external_execution")
    if definition.risk_level in WRITE_RISKS and not policy.dry_run and not policy.approved:
        raise AgentPolicyError(f"Approval is required for {policy.tool_name}")
    checks.append("approval" if definition.risk_level in WRITE_RISKS else "read_only")
    if policy.permissions is not None:
        missing = set(definition.required_permissions).difference(policy.permissions)
        if missing:
            raise AgentPolicyError(
                f"Missing permissions for {policy.tool_name}: {', '.join(sorted(missing))}"
            )
        checks.append("rbac")
    if definition.risk_level == "account" and len(set(policy.account_ids)) > 1:
        raise AgentPolicyError("Account-level settings may only target one account at a time")
    checks.append("account_scope")
    if definition.requires_browser and policy.environment_ready is False:
        raise AgentPolicyError(f"Browser environment is not ready for {policy.tool_name}")
    if definition.requires_browser:
        checks.append("browser_environment")
    if not policy.dry_run and definition.risk_level in WRITE_RISKS and not policy.request_id:
        raise AgentPolicyError(f"A request idempotency key is required for {policy.tool_name}")
    if not policy.dry_run and definition.risk_level in WRITE_RISKS:
        checks.append("idempotency")
    decision = HarnessDecision(
        allowed=True,
        tool_name=policy.tool_name,
        risk_level=definition.risk_level,
        policy_version=policy.policy_version,
        checks=tuple(checks),
    )
    HARNESS_DECISIONS.labels(
        tool=policy.tool_name,
        risk=definition.risk_level,
        status="allowed",
        policy_version=policy.policy_version,
    ).inc()
    return decision


def authorize_tool_call(policy: ToolCallPolicy) -> None:
    """Reject unknown, unapproved, or globally disabled tool executions."""
    try:
        evaluate_tool_call(policy)
    except AgentPolicyError:
        definition = TOOL_REGISTRY.get(policy.tool_name)
        HARNESS_DECISIONS.labels(
            tool=policy.tool_name,
            risk=definition.risk_level if definition is not None else "unknown",
            status="blocked",
            policy_version=policy.policy_version,
        ).inc()
        raise
