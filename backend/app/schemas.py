from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=4096)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: EmailStr
    display_name: str
    status: str
    created_at: datetime
    user_type: Literal["admin", "user"] = "user"


class RoleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str


class UserAdminRead(UserRead):
    roles: list[str] = Field(default_factory=list)
    user_type: Literal["admin", "user"] = "user"


class UserAdminCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=120)
    role_names: list[str] = Field(default_factory=lambda: ["operator"], max_length=10)
    user_type: Literal["admin", "user"] | None = None


class UserStatusUpdate(BaseModel):
    status: str = Field(pattern=r"^(active|disabled)$")


class UserPasswordReset(BaseModel):
    password: str = Field(min_length=8, max_length=128)


class UserAccountScopeUpdate(BaseModel):
    account_ids: list[str] = Field(default_factory=list, max_length=100)


class UserAccountScopeRead(BaseModel):
    user_id: str
    account_ids: list[str] = Field(default_factory=list)


class UserRolesUpdate(BaseModel):
    role_names: list[str] = Field(min_length=1, max_length=10)


class RegisterRequest(LoginRequest):
    display_name: str = Field(default="", max_length=120)


class AccountCreate(BaseModel):
    username: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_]{1,80}$")
    display_name: str = Field(default="", max_length=120)
    provider: str = Field(default="existing_tool", max_length=32)
    daily_limit: int = Field(default=20, ge=1, le=1000)


class AccountRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    display_name: str
    provider: str
    status: str
    daily_limit: int
    created_at: datetime
    updated_at: datetime


class BrowserProfileCreate(BaseModel):
    provider: str = Field(default="bitbrowser", pattern=r"^(bitbrowser|edge_cdp)$")
    name: str = Field(default="", max_length=120)
    profile_id: str = Field(min_length=1, max_length=160)
    cdp_endpoint: str | None = Field(default=None, max_length=255)
    api_base_url: str | None = Field(default=None, max_length=255)
    runtime_dir_ref: str | None = Field(default=None, max_length=255)
    proxy_ref: str | None = Field(default=None, max_length=255)
    max_concurrency: int = Field(default=1, ge=1, le=4)
    lock_ttl_seconds: int = Field(default=1800, ge=30, le=86400)
    tool_version: str = Field(default="", max_length=40)


class BrowserProfileUpdate(BaseModel):
    provider: str | None = Field(default=None, pattern=r"^(bitbrowser|edge_cdp)$")
    name: str | None = Field(default=None, max_length=120)
    profile_id: str | None = Field(default=None, min_length=1, max_length=160)
    cdp_endpoint: str | None = Field(default=None, max_length=255)
    api_base_url: str | None = Field(default=None, max_length=255)
    runtime_dir_ref: str | None = Field(default=None, max_length=255)
    proxy_ref: str | None = Field(default=None, max_length=255)
    status: str | None = Field(default=None, pattern=r"^(active|paused|unhealthy|auth_expired|disabled)$")
    max_concurrency: int | None = Field(default=None, ge=1, le=4)
    lock_ttl_seconds: int | None = Field(default=None, ge=30, le=86400)
    tool_version: str | None = Field(default=None, max_length=40)


class BrowserProfileRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    provider: str
    name: str
    profile_id: str
    cdp_endpoint: str | None
    api_base_url: str | None
    runtime_dir_ref: str | None
    proxy_ref: str | None
    account_id: str | None
    status: str
    max_concurrency: int
    lock_ttl_seconds: int
    tool_version: str
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    last_health_at: datetime | None
    last_health_message: str


class BrowserProfileHealthRead(BaseModel):
    profile_id: str
    status: str
    reachable: bool | None = None
    message: str
    checked_at: datetime


class BrowserProfileBindRequest(BaseModel):
    account_id: str = Field(min_length=1, max_length=36)


class AccountStatusUpdate(BaseModel):
    status: str = Field(pattern=r"^(active|paused|disabled)$")


class AccountImportResult(BaseModel):
    imported: int
    updated: int
    skipped: int
    accounts: list[AccountRead] = Field(default_factory=list)


class AccountHealthRead(BaseModel):
    account_id: str
    status: str
    source: str
    profile_id: str | None = None
    bitbrowser_reachable: bool | None = None
    message: str


class PreflightCheckRead(BaseModel):
    name: str
    ok: bool
    detail: str


class ToolPreflightRead(BaseModel):
    account_source_id: str | None = None
    profile_id: str | None = None
    dry_run_ready: bool
    live_ready: bool
    global_dry_run: bool
    global_write_enabled: bool
    emergency_stop: bool
    checks: list[PreflightCheckRead]


class ModelProviderHealthRead(BaseModel):
    name: str
    provider: str
    model: str | None = None
    configured: bool
    reachable: bool | None = None
    status: str
    detail: str


class ModelHealthRead(BaseModel):
    probe: bool
    llm: ModelProviderHealthRead
    vision: ModelProviderHealthRead


class ModelConfigurationRead(BaseModel):
    provider: str
    base_url: str
    model: str
    temperature: float
    max_tokens: int
    timeout_seconds: int
    api_key_configured: bool
    available_models: list[str] = Field(default_factory=list)


class ModelConfigurationUpdate(BaseModel):
    provider: str = Field(default="qwen", min_length=1, max_length=40)
    base_url: str = Field(min_length=8, max_length=500)
    model: str = Field(min_length=1, max_length=120)
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int = Field(default=2048, ge=64, le=32768)
    timeout_seconds: int = Field(default=60, ge=5, le=300)
    api_key: SecretStr | None = None
    clear_api_key: bool = False


class AccountPolicyUpdate(BaseModel):
    persona: str = Field(default="", max_length=4000)
    language: str = Field(default="English", min_length=1, max_length=40)
    timezone: str = Field(default="UTC", min_length=1, max_length=80)
    allowed_topics: list[str] = Field(default_factory=list, max_length=100)
    blocked_topics: list[str] = Field(default_factory=list, max_length=100)
    limits: dict[str, int] = Field(default_factory=dict)


class AccountPolicyRead(AccountPolicyUpdate):
    model_config = ConfigDict(from_attributes=True)

    id: str
    account_id: str
    version: int
    created_at: datetime
    updated_at: datetime


class AccountGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=255)
    account_ids: list[str] = Field(default_factory=list, max_length=100)


class AccountGroupRead(BaseModel):
    id: str
    name: str
    description: str
    account_ids: list[str] = Field(default_factory=list)


class ContentCreate(BaseModel):
    account_id: str | None = None
    body: str = Field(min_length=1, max_length=10000)
    media_refs: list[str] = Field(default_factory=list, max_length=4)
    source: str = Field(default="manual", max_length=32)
    scheduled_at: datetime | None = None


class ContentUpdate(BaseModel):
    body: str | None = Field(default=None, min_length=1, max_length=10000)
    media_refs: list[str] | None = Field(default=None, max_length=4)
    scheduled_at: datetime | None = None
    status: str | None = Field(default=None, pattern=r"^(draft|pending_review|approved|scheduled|published|failed|archived)$")


class ContentGenerateRequest(BaseModel):
    brief: str | None = Field(default=None, min_length=1, max_length=4000)
    persona: str = Field(default="", max_length=2000)
    language: str = Field(default="English", max_length=40)
    count: int = Field(default=3, ge=1, le=8)
    max_length: int = Field(default=280, ge=1, le=10000)


class ContentGenerateResponse(BaseModel):
    content_id: str
    candidates: list[str]
    notes: str
    model: str
    status: str = "draft_candidates"


class ContentScheduleRequest(BaseModel):
    scheduled_at: datetime | None = None
    idempotency_key: str | None = Field(default=None, max_length=160)


class ContentVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    content_id: str
    version: int
    body: str
    media_refs: list[str]
    created_by: str
    source: str
    created_at: datetime


class MediaPreviewRead(BaseModel):
    ref: str
    kind: str
    exists: bool | None = None
    extension: str | None = None


class ContentPreviewRead(BaseModel):
    content_id: str
    body: str
    media: list[MediaPreviewRead]


class ContentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    account_id: str | None
    created_by: str
    body: str
    media_refs: list[str]
    source: str
    status: str
    scheduled_at: datetime | None
    created_at: datetime
    updated_at: datetime


class TaskCreate(BaseModel):
    type: str = Field(min_length=1, max_length=64)
    target_accounts: list[str] = Field(default_factory=list, max_length=100)
    params: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = False
    idempotency_key: str | None = Field(default=None, max_length=160)
    scheduled_at: datetime | None = None


class TaskRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    type: str
    status: str
    created_by: str
    target_accounts: list[str]
    params: dict[str, Any]
    dry_run: bool
    retry_count: int
    last_error: str | None
    scheduled_at: datetime | None
    managed_role_id: str | None = None
    schedule_timezone: str = ""
    pause_reason: str = ""
    paused_at: datetime | None = None
    paused_by: str | None = None
    created_at: datetime
    updated_at: datetime


class TaskPauseAction(BaseModel):
    reason: str = Field(default="", max_length=500)
    run_now: bool = False


class TaskTemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    type: str = Field(min_length=1, max_length=64)
    target_accounts: list[str] = Field(default_factory=list, max_length=100)
    params: dict[str, Any] = Field(default_factory=dict)
    schedule_type: str = Field(default="manual", pattern=r"^(manual|once|interval|daily|weekly)$")
    schedule_config: dict[str, Any] = Field(default_factory=dict)
    next_run_at: datetime | None = None
    enabled: bool = True


class TaskTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    target_accounts: list[str] | None = Field(default=None, max_length=100)
    params: dict[str, Any] | None = None
    schedule_type: str | None = Field(default=None, pattern=r"^(manual|once|interval|daily|weekly)$")
    schedule_config: dict[str, Any] | None = None
    next_run_at: datetime | None = None
    enabled: bool | None = None


class TaskTemplateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    type: str
    created_by: str
    target_accounts: list[str]
    params: dict[str, Any]
    dry_run: bool
    schedule_type: str
    schedule_config: dict[str, Any]
    next_run_at: datetime | None
    last_run_at: datetime | None
    enabled: bool
    managed_role_id: str | None = None
    schedule_timezone: str = ""
    pause_reason: str = ""
    paused_at: datetime | None = None
    paused_by: str | None = None
    created_at: datetime
    updated_at: datetime


class PublishConfirmation(BaseModel):
    note: str = Field(default="", max_length=1000)
    post_url: str | None = Field(default=None, max_length=500)


class ReplyDraftSelection(BaseModel):
    account_id: str = Field(min_length=1, max_length=120)
    target_post_id: str = Field(min_length=1, max_length=160)
    url: str = Field(default="", max_length=500)
    author_name: str = Field(default="", max_length=160)
    author_handle: str = Field(default="", max_length=120)
    english: str = Field(min_length=1, max_length=1000)
    chinese: str = Field(default="", max_length=1000)
    attach_photo: bool = False


class ReplyPublishCreate(BaseModel):
    drafts: list[ReplyDraftSelection] = Field(min_length=1, max_length=100)
    idempotency_key: str | None = Field(default=None, max_length=160)


class ReplyDraftTextUpdate(BaseModel):
    account_id: str = Field(min_length=1, max_length=120)
    target_post_id: str = Field(min_length=1, max_length=160)
    english: str = Field(min_length=1, max_length=1000)
    chinese: str = Field(default="", max_length=1000)


class ReplyDraftTextUpdateRequest(BaseModel):
    drafts: list[ReplyDraftTextUpdate] = Field(min_length=1, max_length=100)


class ToolInvocationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    task_id: str | None
    tool_name: str
    tool_version: str
    params_summary: dict[str, Any]
    result_summary: dict[str, Any]
    status: str
    created_at: datetime


class TaskExecutionEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    task_id: str
    event_type: str
    status: str
    message: str
    payload_json: dict[str, Any]
    created_at: datetime


class ApprovalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    task_id: str
    status: str
    reviewer_id: str | None
    review_note: str
    created_at: datetime
    updated_at: datetime


class ApprovalDetailRead(ApprovalRead):
    task: TaskRead
    invocations: list[ToolInvocationRead] = Field(default_factory=list)


class ApprovalDecision(BaseModel):
    note: str = Field(default="", max_length=1000)


class AgentPlanRequest(BaseModel):
    user_input: str = Field(min_length=1, max_length=4000)
    account_ids: list[str] = Field(default_factory=list, max_length=100)


class AgentExecutionPlan(BaseModel):
    intent: str = Field(default="unknown", max_length=80)
    tools: list[str] = Field(default_factory=list, max_length=5)
    target_accounts: list[str] = Field(default_factory=list, max_length=100)
    parameters: dict[str, Any] = Field(default_factory=dict)
    steps: list[str] = Field(default_factory=list, max_length=10)
    reason: str = Field(default="", max_length=1000)
    dry_run: bool = True
    approval_required: bool = False
    planner: str = Field(default="rules", max_length=40)

    # Action Agent fields (plan v2). All optional so legacy plans stay valid;
    # the backend fills role/account/profile bindings, never the model.
    action: str = Field(default="", max_length=40)
    task_type: str = Field(default="", max_length=64)
    role_id: str = Field(default="", max_length=36)
    role_name: str = Field(default="", max_length=160)
    account_id: str = Field(default="", max_length=36)
    profile_id: str = Field(default="", max_length=160)
    schedule_type: str = Field(default="", pattern=r"^(|once|daily|weekly|interval)$")
    schedule_config: dict[str, Any] = Field(default_factory=dict)
    timezone: str = Field(default="", max_length=80)
    environment_check: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list, max_length=20)
    plan_version: int = 0
    plan_hash: str = Field(default="", max_length=64)


class AgentPlanResponse(BaseModel):
    intent: str
    selected_tools: list[str]
    risk_level: str
    approval_required: bool
    plan: AgentExecutionPlan
    final_response: str


class AgentAskRequest(BaseModel):
    """A read-only question handled by the operational assistant."""

    thread_id: str | None = Field(default=None, max_length=36)
    message: str = Field(min_length=1, max_length=10000)
    account_ids: list[str] = Field(default_factory=list, max_length=100)
    start_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    mode: str = Field(
        default="auto",
        pattern=r"^(auto|chat|task_environment|task_status|data_content_analysis|data_analysis|content|operations_advice)$",
    )


class AgentAskResponse(BaseModel):
    thread_id: str
    thread_title: str = "\u65b0\u4f1a\u8bdd"
    run_id: str
    intent: str
    mode: str = "auto"
    resolved_mode: str = "auto"
    specialist: str
    answer: str
    presentation: dict[str, Any] = Field(default_factory=dict)
    cards: list[dict[str, Any]] = Field(default_factory=list)
    table: list[dict[str, Any]] = Field(default_factory=list)
    chart: dict[str, Any] = Field(default_factory=dict)
    coverage: dict[str, Any] = Field(default_factory=dict)
    task_scope: dict[str, Any] = Field(default_factory=dict)
    task_filter: dict[str, Any] = Field(default_factory=dict)
    role_filter: dict[str, Any] = Field(default_factory=dict)
    error_groups: list[dict[str, Any]] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    links: list[dict[str, str]] = Field(default_factory=list)
    model_analysis: dict[str, Any] = Field(default_factory=dict)
    context_json: dict[str, Any] = Field(default_factory=dict)
    selected_agents: list[str] = Field(default_factory=list)
    route_trace: list[dict[str, Any]] = Field(default_factory=list)
    supervisor_decision: dict[str, Any] = Field(default_factory=dict)
    route_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    clarification_question: str = ""
    graph_version: str = ""
    memory_candidates: list[dict[str, Any]] = Field(default_factory=list)


class AgentMemoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    account_id: str | None
    managed_role_id: str | None
    memory_type: str
    slot_key: str = ""
    normalized_key: str
    content: str
    source_ref: str
    metadata_json: dict[str, Any]
    importance: float
    status: str
    confidence: float
    expires_at: datetime | None
    active: bool
    last_used_at: datetime | None
    supersedes_id: str | None
    created_at: datetime
    updated_at: datetime


class AgentMemoryReview(BaseModel):
    approve: bool


class AgentThreadCreate(BaseModel):
    title: str = Field(default="\u65b0\u4f1a\u8bdd", min_length=1, max_length=200)
    account_ids: list[str] = Field(default_factory=list, max_length=100)


class AgentThreadUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class AgentThreadRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    title: str
    title_source: str
    title_locked: bool
    title_generated_at: datetime | None
    account_scope: list[str]
    summary: str
    context_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class AgentMessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=10000)


class AgentMessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    thread_id: str
    role: str
    content: str
    metadata_json: dict[str, Any]
    created_at: datetime


class AgentRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    thread_id: str
    prompt_version: str
    graph_version: str
    model: str
    plan: dict[str, Any]
    status: str
    usage: dict[str, Any]
    task_ids: list[str]
    created_at: datetime
    updated_at: datetime


class AgentHandoffRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    from_agent: str
    to_agent: str
    handoff_type: str
    payload_json: dict[str, Any]
    confidence: float
    source_run_id: str
    created_at: datetime


class AgentThreadDetailRead(AgentThreadRead):
    messages: list[AgentMessageRead] = Field(default_factory=list)
    runs: list[AgentRunRead] = Field(default_factory=list)


class AgentRunAction(BaseModel):
    note: str = Field(default="", max_length=1000)


class AgentActionPreviewRequest(BaseModel):
    """Natural-language task planning request handled by the Action Agent."""

    message: str = Field(min_length=1, max_length=4000)
    thread_id: str | None = Field(default=None, max_length=36)
    account_ids: list[str] = Field(default_factory=list, max_length=100)
    prepare_environment: bool = False
    dry_run: bool | None = None


class AgentActionConfirmRequest(BaseModel):
    plan_hash: str = Field(min_length=8, max_length=64)
    dry_run: bool | None = None
    note: str = Field(default="", max_length=1000)


class AgentActionDraftPayload(BaseModel):
    run_id: str
    thread_id: str = ""
    graph_version: str = "action-graph-v1"
    action: str
    task_type: str = ""
    role_id: str = ""
    role_name: str = ""
    account_id: str = ""
    profile_id: str = ""
    schedule_type: str = ""
    schedule_config: dict[str, Any] = Field(default_factory=dict)
    timezone: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    environment: dict[str, Any] = Field(default_factory=dict)
    card: dict[str, Any] = Field(default_factory=dict)
    plan: AgentExecutionPlan = Field(default_factory=AgentExecutionPlan)
    error_code: str = ""
    message: str = ""
    graph_trace: list[dict[str, Any]] = Field(default_factory=list)


class AgentActionConfirmResponse(BaseModel):
    run_id: str
    created: str
    task_id: str = ""
    template_id: str = ""
    status: str
    scheduled_at: datetime | None = None
    next_run_at: datetime | None = None
    message: str = ""


class AgentCheckpointRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    node: str
    state_ref: dict[str, Any]
    created_at: datetime


class AnalyticsOverview(BaseModel):
    active_accounts: int
    total_accounts: int = 0
    managed_roles_total: int = 0
    operational_roles: int = 0
    users_total: int = 0
    pending_tasks: int
    task_templates_total: int = 0
    paused_task_templates: int = 0
    pending_approvals: int
    content_drafts: int
    content_pending_review: int
    tasks_success: int
    tasks_failed: int
    browser_profiles_total: int = 0
    browser_profiles_active: int = 0
    analysis_runs: int = 0
    analysis_runs_completed: int = 0
    analysis_runs_failed: int = 0
    analysis_items: int = 0
    services: dict[str, str] = Field(default_factory=dict)
    risk_controls: dict[str, bool] = Field(default_factory=dict)


class MetricsUpsert(BaseModel):
    account_id: str
    metric_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    impressions: int = Field(default=0, ge=0)
    likes: int = Field(default=0, ge=0)
    replies: int = Field(default=0, ge=0)
    reposts: int = Field(default=0, ge=0)
    views: int = Field(default=0, ge=0)
    posts: int = Field(default=0, ge=0)


class MetricsRead(MetricsUpsert):
    model_config = ConfigDict(from_attributes=True)

    id: str
    created_at: datetime
    updated_at: datetime


class MetricsReport(BaseModel):
    start_date: str
    end_date: str
    labels: list[str]
    series: dict[str, list[int]]
    totals: dict[str, int]


class AnalysisRunCreate(BaseModel):
    kind: str = Field(pattern=r"^(competitor|main_post|reply)$")
    source: str = Field(default="plugin_json", max_length=64)
    account_id: str | None = None
    competitor_handle: str | None = Field(default=None, max_length=80)


class AnalysisRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    source: str
    status: str
    queue_name: str = "browser"
    dispatch_attempt: int = 0
    queued_at: datetime | None = None
    requested_by: str
    account_id: str | None
    competitor_handle: str | None
    item_count: int
    error_message: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AnalysisImportRequest(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list, max_length=5000)
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class AnalysisExportRequest(BaseModel):
    payload: dict[str, Any]


class AnalysisImportResult(BaseModel):
    run_id: str
    kind: str
    imported: int
    skipped: int
    item_count: int
    status: str


class AnalysisQueueResponse(BaseModel):
    run_id: str
    status: str
    queue_id: str


class EmergencyStopUpdate(BaseModel):
    enabled: bool


class EmergencyStopRead(BaseModel):
    enabled: bool
    source: str


class SystemCapabilitiesRead(BaseModel):
    agent_actions_enabled: bool
    agent_write_tools_enabled: bool
    agent_require_approval_for_write: bool
    browser_environment_preparation_enabled: bool
    global_dry_run: bool
    global_write_enabled: bool


class AnalysisCollectRequest(BaseModel):
    account_ids: list[str] = Field(default_factory=list, max_length=20)
    max_scrolls: int = Field(default=5, ge=1, le=20)
    candidate_limit: int = Field(default=10, ge=1, le=100)


class AnalyticsCollectionConfigUpdate(BaseModel):
    enabled: bool = True
    window_start: str = Field(default="02:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    window_end: str = Field(default="05:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    max_scrolls: int = Field(default=240, ge=1, le=2000)
    max_records: int = Field(default=500, ge=1, le=2000)
    max_attempts: int = Field(default=3, ge=1, le=10)
    retry_delay_seconds: int = Field(default=60, ge=10, le=1800)


class AnalyticsCollectionJobRead(BaseModel):
    account_id: str
    role_name: str
    kind: str
    enabled: bool
    window: str
    max_scrolls: int
    max_records: int
    last_status: str = "not_collected"
    last_count: int = 0
    last_finished_at: datetime | None = None
    last_error: str = ""


class AnalyticsCollectionConfigRead(AnalyticsCollectionConfigUpdate):
    version: int
    updated_at: datetime
    jobs: list[AnalyticsCollectionJobRead] = Field(default_factory=list)


class AnalysisItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    kind: str
    item_key: str
    platform_id: str | None
    parent_platform_id: str | None
    author_handle: str
    parent_author_handle: str
    text: str
    published_at: str
    metric_date: str
    likes: int
    replies: int
    reposts: int
    views: int
    engagement: int
    metadata_json: dict[str, Any]


class AnalysisSummaryRead(BaseModel):
    run_id: str
    kind: str
    item_count: int
    relation_count: int
    totals: dict[str, int]
    by_date: dict[str, int]
    top_items: list[AnalysisItemRead] = Field(default_factory=list)


class CompetitorTargetCreate(BaseModel):
    handle: str = Field(min_length=1, max_length=80, pattern=r"^@?[A-Za-z0-9_]{1,80}$")
    display_name: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=1000)


class CompetitorTargetUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)
    enabled: bool | None = None


class CompetitorCollectionConfigUpdate(BaseModel):
    account_id: str
    enabled: bool = True
    window_start: str = Field(default="02:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    window_end: str = Field(default="05:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    max_scrolls: int = Field(default=600, ge=1, le=2000)
    max_records: int = Field(default=500, ge=1, le=2000)
    max_attempts: int = Field(default=3, ge=1, le=10)
    retry_delay_seconds: int = Field(default=60, ge=10, le=1800)


class CompetitorTargetRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    handle: str
    display_name: str
    notes: str
    enabled: bool
    created_by: str
    created_at: datetime
    updated_at: datetime


class StructuredAnalysisRequest(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list, max_length=5000)


class ToolExecutionRead(BaseModel):
    success: bool
    data: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    message: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)


class RoleLookupRequest(BaseModel):
    query: str = Field(min_length=1, max_length=160)


class RoleLookupCandidate(BaseModel):
    role_id: str
    name: str


class RoleLookupRead(BaseModel):
    candidates: list[RoleLookupCandidate] = Field(default_factory=list)


class ManagedRoleCreate(BaseModel):
    role_id: str = Field(min_length=1, max_length=160)


class ManagedRoleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    role_id: str
    name: str
    profile_id: str
    account_id: str | None
    x_account: str
    language: str
    region: str
    persona: str
    sync_status: str
    created_at: datetime
    synced_at: datetime | None
    updated_at: datetime


class RoleMediaRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    role_id: str
    source_type: str
    source_id: str
    filename: str
    description: str
    caption_text: str
    prompt_summary: str
    available: bool
    used: bool
    synced_at: datetime | None
