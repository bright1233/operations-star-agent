from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

REQUESTS = Counter(
    "x_agent_ops_http_requests_total",
    "Total HTTP requests",
    ("method", "path", "status"),
)
REQUEST_LATENCY = Histogram(
    "x_agent_ops_http_request_duration_seconds",
    "HTTP request duration",
    ("method", "path"),
)
IN_FLIGHT = Gauge("x_agent_ops_http_in_flight_requests", "Requests currently being served")
AGENT_ROUTES = Counter(
    "x_agent_ops_agent_routes_total",
    "Supervisor route decisions",
    ("route", "intent"),
)
AGENT_HANDOFFS = Counter(
    "x_agent_ops_agent_handoffs_total",
    "Structured handoffs between specialist agents",
    ("from_agent", "to_agent"),
)
AGENT_NODE_LATENCY = Histogram(
    "x_agent_ops_agent_node_duration_seconds",
    "Specialist agent node duration",
    ("agent",),
)
TASK_EXECUTIONS = Counter(
    "x_agent_ops_task_executions_total",
    "Completed tool executions by result status",
    ("tool", "status"),
)
BROWSER_SESSION_ATTEMPTS = Counter(
    "x_agent_ops_browser_session_attempts_total",
    "Browser CDP and Selenium session attempts",
    ("stage", "result"),
)
TASK_QUEUE_DEPTH = Gauge(
    "x_agent_ops_task_queue_depth",
    "Tasks waiting for scheduler dispatch",
    ("status",),
)
TASK_RETRIES = Counter(
    "x_agent_ops_task_retries_total",
    "Automatic task retries scheduled",
    ("tool", "error_code"),
)
TASK_LEASE_REFRESHES = Counter(
    "x_agent_ops_task_lease_refreshes_total",
    "Worker execution lease refreshes",
    ("result",),
)
TASK_STALE_RECOVERIES = Counter(
    "x_agent_ops_task_stale_recoveries_total",
    "Tasks and analysis runs recovered after a stale lease",
    ("resource", "action"),
)
MODEL_REQUESTS = Counter(
    "x_agent_ops_model_requests_total",
    "Structured model requests",
    ("model", "status"),
)
MODEL_LATENCY = Histogram(
    "x_agent_ops_model_request_duration_seconds",
    "Structured model request latency",
    ("model",),
)
MEMORY_RETRIEVALS = Counter(
    "x_agent_ops_memory_retrievals_total",
    "Durable Agent memory retrievals",
    ("status",),
)
MEMORY_WRITES = Counter(
    "x_agent_ops_memory_writes_total",
    "Durable Agent memory lifecycle writes",
    ("status",),
)
MEMORY_EXPIRED = Counter(
    "x_agent_ops_memory_expired_total",
    "Durable Agent memories marked expired",
)
GRAPH_CHECKPOINTS = Counter(
    "x_agent_ops_graph_checkpoints_total",
    "Persisted LangGraph business checkpoints",
    ("node",),
)
HARNESS_DECISIONS = Counter(
    "x_agent_ops_harness_decisions_total",
    "Deterministic Harness policy decisions",
    ("tool", "risk", "status", "policy_version"),
)
TASK_TRANSITIONS = Counter(
    "x_agent_ops_task_transitions_total",
    "Validated task lifecycle transitions",
    ("from_status", "to_status", "result"),
)


def render_metrics() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
