import os
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TOOLS_ROOT = PROJECT_ROOT / "tools"
BACKEND_ROOT = PROJECT_ROOT / "backend"


def _portable_defaults() -> dict[str, str]:
    return {
        "model_config_path": str(BACKEND_ROOT / "data" / "model_config.json"),
        "x_auto_post_root": str(TOOLS_ROOT / "x-auto-post"),
        "existing_accounts_path": str(TOOLS_ROOT / "browser-accounts" / "accounts.json"),
        "existing_roles_path": str(TOOLS_ROOT / "x-auto-post" / "config" / "roles.json"),
        "engagement_root": str(TOOLS_ROOT / "x-auto-engagement"),
        "engagement_settings_path": str(TOOLS_ROOT / "x-auto-engagement" / "config" / "settings.json"),
    }


class Settings(BaseSettings):
    app_name: str = "运营星智能体系统 API"
    app_env: str = "development"
    api_prefix: str = "/api/v1"
    secret_key: str = "development-only-secret-key-change-me-32"
    access_token_minutes: int = 60
    refresh_token_days: int = 14
    database_url: str = "sqlite+aiosqlite:///./data/app.db"
    redis_url: str = "redis://127.0.0.1:6379/0"
    cors_origins: str = "http://localhost:5173"
    allow_self_register: bool = False
    # Live external execution must be explicitly enabled per environment.
    allow_existing_tool_execution: bool = False
    tool_timeout_seconds: int = 120
    x_auto_post_timeout_seconds: int = 900
    reply_timeout_seconds: int = 900
    bitbrowser_api_url: str = "http://127.0.0.1:54345"
    browser_health_timeout_seconds: int = 10
    browser_max_concurrency: int = 1
    browser_profile_config_path: str = ""
    browser_chromedriver_path: str = ""
    global_dry_run: bool = True
    global_write_enabled: bool = False
    shared_workspace: bool = False
    emergency_stop: bool = False
    worker_concurrency: int = 1
    worker_processes: int = 1
    auto_start_worker: bool = False
    worker_start_timeout_seconds: int = 10
    # Celery control replies can be delayed while a solo worker is executing
    # a browser task. Keep readiness from reporting a false negative during
    # that short window while still bounding the probe.
    worker_probe_timeout_seconds: float = 5.0
    worker_watchdog_interval_seconds: int = 10
    worker_log_path: str = "runtime/celery_worker.log"
    max_task_retries: int = 3
    task_execution_lease_seconds: int = 300
    task_execution_heartbeat_seconds: int = 30
    analysis_dispatch_lease_seconds: int = 120
    retry_backoff_base_seconds: float = 2.0
    scheduler_leader_lock_seconds: int = 45
    account_lock_ttl_seconds: int = 1800
    default_daily_post_limit: int = 1
    default_daily_reply_limit: int = 20
    default_daily_like_limit: int = 3
    require_approval_for_post: bool = True
    require_approval_for_reply: bool = True
    require_approval_for_like: bool = True

    vcms_base_url: str = os.environ.get("UNIFIED_CONSOLE_VCMS_BASE_URL", "https://vcms.topfics.com")
    vcms_token: SecretStr = SecretStr(os.environ.get("UNIFIED_CONSOLE_VCMS_TOKEN", ""))
    platform_api_base_url: str = os.environ.get("UNIFIED_CONSOLE_PLATFORM_API_BASE_URL", "https://qa-vcms.topfics.com")
    platform_api_token: SecretStr = SecretStr(os.environ.get("UNIFIED_CONSOLE_PLATFORM_API_TOKEN", ""))
    role_sync_timeout_seconds: int = 30
    scheduler_interval_seconds: int = 30

    # Model settings are disabled by default so local development never calls an external API unexpectedly.
    llm_provider: str = "qwen"
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = "qwen3.6-flash"
    llm_temperature: float = 0.2
    llm_max_tokens: int = 2048
    llm_timeout_seconds: int = 60
    llm_max_retries: int = 2
    llm_enable_structured_output: bool = True
    model_config_path: str = "data/model_config.json"
    agent_router_model: str = "qwen3.6-flash"
    agent_chat_model: str = "qwen3.6-flash"
    agent_status_model: str = "qwen3.6-flash"
    agent_data_model: str = "qwen3.6-flash"
    agent_planner_model: str = "qwen3.6-flash"
    agent_content_model: str = "qwen3.6-flash"
    agent_analysis_model: str = "qwen3.6-flash"
    agent_advice_model: str = "qwen3.6-flash"
    agent_review_model: str = "qwen3.6-flash"
    agent_max_tool_calls: int = 5
    agent_max_steps: int = 10
    agent_allow_write_tools: bool = False
    agent_require_approval_for_write: bool = True
    agent_allow_arbitrary_code: bool = False
    # Action Agent (natural-language task creation). Disabled by default and
    # enabled per environment during the staged rollout.
    agent_actions_enabled: bool = False
    agent_actions_prepare_environment: bool = False
    agent_action_draft_ttl_minutes: int = 30
    agent_memory_retrieval_limit: int = 12
    agent_memory_min_relevance_score: float = 1.1
    agent_memory_candidate_ttl_days: int = 14
    agent_memory_default_ttl_days: int = 180
    agent_memory_cleanup_interval_seconds: int = 3600

    # Browser environment preflight shared by the Action Agent and operators.
    browser_prepare_max_attempts: int = 3
    browser_prepare_retry_base_seconds: float = 1.0
    browser_prepare_open_wait_seconds: float = 5.0
    browser_cdp_ready_timeout_seconds: int = 10

    vision_enabled: bool = False
    vision_provider: str = ""
    vision_base_url: str = ""
    vision_api_key: SecretStr = SecretStr("")
    vision_model: str = ""
    vision_temperature: float = 0.3
    vision_max_tokens: int = 1000
    vision_timeout_seconds: int = 60
    vision_max_images: int = 1
    vision_max_image_mb: int = 5
    vision_allowed_hosts: str = ""
    vision_max_redirects: int = 2
    vision_fallback_text_only: bool = True
    vision_analyze_video: bool = False

    media_root: str = "data/media"
    web_runtime_root: str = "data/runtime/web"
    media_allowed_hosts: str = ""

    x_auto_post_root: str = _portable_defaults()["x_auto_post_root"]
    existing_accounts_path: str = _portable_defaults()["existing_accounts_path"]
    existing_roles_path: str = _portable_defaults()["existing_roles_path"]
    engagement_root: str = _portable_defaults()["engagement_root"]
    engagement_settings_path: str = _portable_defaults()["engagement_settings_path"]
    engagement_python_path: str = ""
    sentry_dsn: str = ""

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_ROOT / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    @model_validator(mode="after")
    def validate_runtime_safety(self) -> "Settings":
        for field_name, value in _portable_defaults().items():
            current = str(getattr(self, field_name, ""))
            explicit = field_name in self.model_fields_set or bool(os.environ.get(field_name.upper()))
            if not explicit or "tyk" in current.casefold():
                setattr(self, field_name, value)
            elif current and not Path(current).is_absolute():
                setattr(self, field_name, str((PROJECT_ROOT / current).resolve()))
        if self.access_token_minutes < 5:
            raise ValueError("ACCESS_TOKEN_MINUTES must be at least 5")
        if self.refresh_token_days < 1:
            raise ValueError("REFRESH_TOKEN_DAYS must be at least 1")
        if self.tool_timeout_seconds < 1:
            raise ValueError("TOOL_TIMEOUT_SECONDS must be positive")
        if self.x_auto_post_timeout_seconds < 60:
            raise ValueError("X_AUTO_POST_TIMEOUT_SECONDS must be at least 60")
        if self.reply_timeout_seconds < 60:
            raise ValueError("REPLY_TIMEOUT_SECONDS must be at least 60")
        if self.browser_health_timeout_seconds < 1:
            raise ValueError("BROWSER_HEALTH_TIMEOUT_SECONDS must be positive")
        if self.browser_max_concurrency < 1:
            raise ValueError("BROWSER_MAX_CONCURRENCY must be positive")
        if self.worker_concurrency < 1:
            raise ValueError("WORKER_CONCURRENCY must be positive")
        if not 1 <= self.worker_processes <= 4:
            raise ValueError("WORKER_PROCESSES must be between 1 and 4")
        if self.worker_start_timeout_seconds < 1:
            raise ValueError("WORKER_START_TIMEOUT_SECONDS must be positive")
        if self.worker_probe_timeout_seconds <= 0:
            raise ValueError("WORKER_PROBE_TIMEOUT_SECONDS must be positive")
        if self.agent_memory_min_relevance_score < 0:
            raise ValueError("AGENT_MEMORY_MIN_RELEVANCE_SCORE cannot be negative")
        if self.worker_watchdog_interval_seconds < 2:
            raise ValueError("WORKER_WATCHDOG_INTERVAL_SECONDS must be at least 2")
        if self.max_task_retries < 0:
            raise ValueError("MAX_TASK_RETRIES cannot be negative")
        if self.task_execution_lease_seconds < 60:
            raise ValueError("TASK_EXECUTION_LEASE_SECONDS must be at least 60")
        if self.task_execution_heartbeat_seconds < 5:
            raise ValueError("TASK_EXECUTION_HEARTBEAT_SECONDS must be at least 5")
        if self.task_execution_heartbeat_seconds >= self.task_execution_lease_seconds:
            raise ValueError("TASK_EXECUTION_HEARTBEAT_SECONDS must be shorter than the execution lease")
        if self.analysis_dispatch_lease_seconds < 30:
            raise ValueError("ANALYSIS_DISPATCH_LEASE_SECONDS must be at least 30")
        if self.agent_memory_retrieval_limit < 1 or self.agent_memory_retrieval_limit > 100:
            raise ValueError("AGENT_MEMORY_RETRIEVAL_LIMIT must be between 1 and 100")
        if self.agent_memory_candidate_ttl_days < 1:
            raise ValueError("AGENT_MEMORY_CANDIDATE_TTL_DAYS must be positive")
        if self.agent_memory_default_ttl_days < 1:
            raise ValueError("AGENT_MEMORY_DEFAULT_TTL_DAYS must be positive")
        if self.agent_memory_cleanup_interval_seconds < 60:
            raise ValueError("AGENT_MEMORY_CLEANUP_INTERVAL_SECONDS must be at least 60")
        if self.app_env.lower() in {"prod", "production"}:
            if self.secret_key == "development-only-secret-key-change-me-32" or len(self.secret_key) < 32:
                raise ValueError("SECRET_KEY must be a non-default value with at least 32 characters in production")
            if self.global_write_enabled and self.global_dry_run:
                raise ValueError("GLOBAL_WRITE_ENABLED cannot be true while GLOBAL_DRY_RUN is enabled")
            if "*" in self.cors_origin_list:
                raise ValueError("CORS_ORIGINS cannot contain * in production")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
