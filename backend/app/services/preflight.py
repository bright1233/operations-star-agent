"""Read-only checks required before running an existing X tool."""

from __future__ import annotations

import json
import os
import importlib.util
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.services.controls import get_emergency_stop


def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": ok, "detail": detail}


def _load_json(path: Path) -> tuple[Any | None, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig")), None
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        return None, str(exc)


def run_preflight(
    *,
    account_source_id: str | None = None,
    profile_id: str | None = None,
) -> dict[str, Any]:
    """Return safe diagnostics without invoking the external browser tools."""
    checks: list[dict[str, Any]] = []
    root = Path(os.path.expandvars(settings.x_auto_post_root)).expanduser()
    cli = root / "app" / "cli.py"
    post_settings = root / "config" / "settings.json"
    engagement_root = Path(os.path.expandvars(settings.engagement_root)).expanduser()
    engagement_settings_path = Path(os.path.expandvars(settings.engagement_settings_path)).expanduser()
    reply_runner = Path(__file__).resolve().parents[1] / "tools" / "x_reply_runner.py"
    checks.append(_check("x_auto_post_root", root.is_dir(), "Configured x-auto-post root"))
    checks.append(_check("x_auto_post_cli", cli.is_file(), "Existing x-auto-post CLI"))
    checks.append(_check("x_auto_post_settings", post_settings.is_file(), "Existing x-auto-post settings"))
    engagement_settings, engagement_error = _load_json(engagement_settings_path)
    checks.append(_check("engagement_root", engagement_root.is_dir(), "Existing x-auto-engagement root"))
    checks.append(_check("engagement_runner", (engagement_root / "app" / "runner.py").is_file(), "Existing engagement Runner"))
    checks.append(_check("engagement_settings", engagement_error is None and isinstance(engagement_settings, dict), "Engagement settings JSON" if engagement_error is None else "Engagement settings unavailable"))
    checks.append(_check("selenium_cdp_runner", reply_runner.is_file(), "Selenium/CDP reply Runner"))
    checks.append(_check("selenium_dependency", importlib.util.find_spec("selenium") is not None, "Selenium is installed in the active Python environment"))

    external_enabled = bool(settings.allow_existing_tool_execution)
    checks.append(_check("external_execution", external_enabled, "External tool execution is enabled" if external_enabled else "ALLOW_EXISTING_TOOL_EXECUTION is false"))
    emergency_stop, emergency_source = get_emergency_stop()
    checks.append(_check("emergency_stop", not emergency_stop, "Emergency stop is disabled" if not emergency_stop else f"Emergency stop is enabled ({emergency_source})"))

    path_checks = {
        "x_auto_post_root",
        "x_auto_post_cli",
        "x_auto_post_settings",
        "engagement_root",
        "engagement_runner",
        "engagement_settings",
        "selenium_cdp_runner",
        "selenium_dependency",
    }
    paths_ready = all(item["ok"] for item in checks if item["name"] in path_checks)
    dry_run_ready = paths_ready and external_enabled
    live_ready = dry_run_ready and not settings.global_dry_run and settings.global_write_enabled and not emergency_stop
    return {
        "account_source_id": account_source_id,
        "profile_id": profile_id,
        "dry_run_ready": dry_run_ready,
        "live_ready": live_ready,
        "global_dry_run": settings.global_dry_run,
        "global_write_enabled": settings.global_write_enabled,
        "emergency_stop": emergency_stop,
        "checks": checks,
    }
