from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ToolContext:
    request_id: str
    user_id: str
    account_id: str | None = None
    account_ids: tuple[str, ...] = ()
    dry_run: bool = True
    approved: bool = False
    allow_external_execution: bool = False
    # Optional effective permissions propagated by API/Worker. ``None`` keeps
    # compatibility for callers whose RBAC has already been checked upstream.
    permissions: tuple[str, ...] | None = None


@dataclass
class ToolResult:
    success: bool
    data: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    message: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)


class ToolAdapter(Protocol):
    definition_name: str

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult: ...
