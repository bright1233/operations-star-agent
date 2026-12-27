"""Durable, redacted LangGraph trace records for business workflows.

The graph is invoked as a bounded request. Records are still not a native
LangGraph runtime checkpoint, but they now include a safe business-resume
boundary: plan/routing metadata can be reloaded without replaying credentials
or raw tool output. This is sufficient for approval waits and retrying a
failed orchestration boundary while a native checkpointer remains optional.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import GRAPH_CHECKPOINTS
from app.models import AgentCheckpoint

SENSITIVE_KEYS = frozenset({"token", "cookie", "password", "secret", "authorization", "api_key"})
MAX_STRING_CHARS = 2000
MAX_LIST_ITEMS = 50
MAX_DEPTH = 5
RESUME_KEYS = frozenset(
    {
        "run_id",
        "thread_id",
        "flow",
        "intent",
        "action",
        "task_type",
        "role_id",
        "account_id",
        "schedule_type",
        "schedule_config",
        "plan_hash",
        "plan_version",
        "selected_agents",
        "capabilities",
        "communication_mode",
        "approval_status",
        "execution_status",
    }
)


def redact_checkpoint(value: Any, *, depth: int = 0) -> Any:
    """Keep trace state useful for diagnosis while excluding credentials and huge payloads."""
    if depth > MAX_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if any(part in key_text.casefold() for part in SENSITIVE_KEYS):
                result[key_text] = "[REDACTED]"
            else:
                result[key_text] = redact_checkpoint(item, depth=depth + 1)
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [redact_checkpoint(item, depth=depth + 1) for item in list(value)[:MAX_LIST_ITEMS]]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        return value[:MAX_STRING_CHARS]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)[:MAX_STRING_CHARS]


def build_resume_payload(state: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only structured fields that are safe to use at a resume boundary."""

    payload = {key: state[key] for key in RESUME_KEYS if key in state}
    payload["resume_boundary"] = str(state.get("current_phase") or state.get("node") or "unknown")
    payload["state_version"] = str(
        state.get("shared_state_version") or state.get("graph_version") or "unknown"
    )
    return redact_checkpoint(payload)


async def persist_graph_trace(
    session: AsyncSession,
    *,
    run_id: str,
    trace: Sequence[Mapping[str, Any]] | None,
    base_state: Mapping[str, Any] | None = None,
) -> int:
    """Persist one redacted trace record per graph node for replay and audit."""
    count = 0
    for item in trace or []:
        node = str(item.get("node") or "graph")[:80]
        state_ref = dict(base_state or {})
        state_ref.update({key: value for key, value in item.items() if key not in {"node", "status"}})
        session.add(
            AgentCheckpoint(
                run_id=run_id,
                node=node,
                state_ref=redact_checkpoint(state_ref),
            )
        )
        GRAPH_CHECKPOINTS.labels(node=node).inc()
        count += 1
    return count


async def latest_graph_checkpoint(
    session: AsyncSession, *, run_id: str
) -> AgentCheckpoint | None:
    return await session.scalar(
        select(AgentCheckpoint)
        .where(AgentCheckpoint.run_id == run_id)
        .order_by(AgentCheckpoint.created_at.desc())
        .limit(1)
    )


async def latest_resume_payload(
    session: AsyncSession, *, run_id: str
) -> dict[str, Any] | None:
    """Return the latest safe business-resume payload, if one was recorded."""

    checkpoint = await latest_graph_checkpoint(session, run_id=run_id)
    if checkpoint is None:
        return None
    payload = checkpoint.state_ref.get("resume_payload") if isinstance(checkpoint.state_ref, dict) else None
    return dict(payload) if isinstance(payload, dict) else None
