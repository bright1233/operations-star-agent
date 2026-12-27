from dataclasses import dataclass
from pathlib import Path

from app.core.config import TOOLS_ROOT, settings


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    version: str
    description: str
    risk_level: str
    source_path: str
    # Operator task execution defaults to Live; callers still pass an
    # explicit context and the Worker applies the final safety gates.
    dry_run_default: bool = False
    # Governance metadata consumed by the Agent Harness and exposed to
    # planning/observability layers.  Keeping this on the registry makes a
    # Skill self-describing without importing its implementation module.
    required_permissions: tuple[str, ...] = ()
    requires_browser: bool = False
    max_retries: int = 0
    idempotency_scope: str = "task"


TOOL_REGISTRY: dict[str, ToolDefinition] = {
    "x.account.read": ToolDefinition(
        name="x.account.read",
        version="0.1.0",
        description="Read account profile and health information.",
        risk_level="read",
        source_path=settings.existing_accounts_path,
    ),
    "x.post.generate": ToolDefinition(
        name="x.post.generate",
        version="0.1.0",
        description="Generate post candidates from existing post tooling.",
        risk_level="generate",
        source_path=str(TOOLS_ROOT / "x-auto-post" / "app"),
    ),
    "x.post.publish": ToolDefinition(
        name="x.post.publish",
        version="0.1.0",
        description="Publish a reviewed post through the existing post runner.",
        risk_level="write_high",
        source_path=str(TOOLS_ROOT / "x-auto-post" / "app"),
        required_permissions=("task.execute", "content.publish"),
        requires_browser=True,
        max_retries=2,
    ),
    "x.reply.draft": ToolDefinition(
        name="x.reply.draft",
        version="0.1.0",
        description="Generate reply drafts for operator review.",
        risk_level="generate",
        source_path=str(Path(__file__).resolve().with_name("x_reply_runner.py")),
        # Draft collection still attaches Selenium to a BitBrowser/CDP
        # profile, so it must pass the same environment preflight as other
        # browser-backed tools.
        requires_browser=True,
        max_retries=1,
    ),
    "x.reply.publish": ToolDefinition(
        name="x.reply.publish",
        version="0.1.0",
        description="Publish reviewed replies through Selenium attached to BitBrowser CDP profiles.",
        risk_level="write_high",
        source_path=str(Path(__file__).resolve().with_name("x_reply_runner.py")),
        required_permissions=("task.execute", "content.reply"),
        requires_browser=True,
        max_retries=2,
    ),
    "x.browser.collect": ToolDefinition(
        name="x.browser.collect",
        version="0.1.0",
        description="Collect bounded X candidates through Selenium attached to BitBrowser CDP profiles.",
        risk_level="read",
        source_path=str(Path(__file__).resolve().with_name("x_reply_runner.py")),
        required_permissions=("analytics.read",),
        requires_browser=True,
        max_retries=2,
    ),
    "media.image.analyze": ToolDefinition(
        name="media.image.analyze",
        version="0.1.0",
        description="Analyze one remote image for structured operational context.",
        risk_level="read",
        source_path=str(TOOLS_ROOT / "x-auto-comment-assistant" / "analytics"),
    ),
    "x.engagement.analyze": ToolDefinition(
        name="x.engagement.analyze",
        version="0.1.0",
        description="Aggregate interaction metrics for the analysis center.",
        risk_level="read",
        source_path=settings.engagement_root,
    ),
    "x.engagement.run": ToolDefinition(
        name="x.engagement.run",
        version="0.1.0",
        description="Run bounded timeline browsing sessions with optional approved likes.",
        risk_level="write_high",
        source_path=str(TOOLS_ROOT / "x-auto-engagement" / "app" / "runner.py"),
        required_permissions=("task.execute", "engagement.run"),
        requires_browser=True,
        max_retries=2,
    ),
    "x.competitor.analyze": ToolDefinition(
        name="x.competitor.analyze",
        version="0.1.0",
        description="Analyze competitor posts using existing extension logic.",
        risk_level="read",
        source_path=str(TOOLS_ROOT / "x-auto-comment-assistant" / "analytics"),
    ),
    "x.main_post.analyze": ToolDefinition(
        name="x.main_post.analyze",
        version="0.1.0",
        description="Analyze owned main posts using the shared structured analysis contract.",
        risk_level="read",
        source_path=str(TOOLS_ROOT / "x-auto-post" / "app"),
    ),
    "x.reply.analyze": ToolDefinition(
        name="x.reply.analyze",
        version="0.1.0",
        description="Analyze reply records and their parent-post relationships.",
        risk_level="read",
        source_path=str(TOOLS_ROOT / "x-auto-comment-assistant" / "analytics"),
    ),
}


def list_tools() -> list[ToolDefinition]:
    return list(TOOL_REGISTRY.values())
