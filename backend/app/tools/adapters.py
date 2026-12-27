import json
import os
import re
import subprocess
import sys
import tempfile
from os import path as os_path
from pathlib import Path
from typing import Any, ClassVar

from app.agent.contracts import AgentPolicyError
from app.agent.harness import ToolCallPolicy, authorize_tool_call
from app.agent.vision import VisionClientError, get_vision_client
from app.core.config import settings
from app.services.reply_policy import validate_reply_params
from app.tools.base import ToolContext, ToolResult

KEY_VALUE_PATTERN = re.compile(r"(?P<key>[A-Za-z][A-Za-z0-9]*)=(?P<value>[^ ]*)")
ACCOUNT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$")


def parse_key_values(output: str) -> dict[str, str]:
    return {match.group("key"): match.group("value") for match in KEY_VALUE_PATTERN.finditer(output)}


def _tool_error_message(output: str) -> str:
    if "copy model configuration is missing" in output.lower():
        return "文案模型 API Key 未配置，请在系统设置中保存模型配置后重试"
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines:
        return "外部工具执行失败"
    summary = lines[-1]
    if ": " in summary and ("Error:" in summary or "Exception:" in summary):
        summary = summary.split(": ", 1)[1]
    return summary[:500]


def _blocked(name: str, context: ToolContext) -> ToolResult | None:
    try:
        authorize_tool_call(
            ToolCallPolicy(
                tool_name=name,
                account_ids=context.account_ids or ((context.account_id,) if context.account_id else ()),
                dry_run=context.dry_run,
                approved=context.approved,
                external_execution_enabled=context.allow_external_execution,
                permissions=context.permissions,
                request_id=context.request_id,
                environment_ready=True,
            )
        )
    except AgentPolicyError as exc:
        code = "EXTERNAL_EXECUTION_DISABLED" if not context.allow_external_execution else "AGENT_POLICY_BLOCKED"
        return ToolResult(
            success=False,
            error_code=code,
            message=str(exc),
        )
    return None


def _run_reply_browser_operation(
    operation: str,
    payload: dict[str, Any],
    context: ToolContext,
) -> dict[str, Any]:
    """Run one task-scoped Selenium operation in a cancellable child process."""
    run_dir = Path(settings.web_runtime_root).resolve() / "tasks" / context.request_id
    run_dir.mkdir(parents=True, exist_ok=True)
    request_file = run_dir / f"{operation}_request.json"
    result_file = run_dir / f"{operation}_result.json"
    request = {
        **payload,
        "event_root": str(run_dir),
        "cancel_file": str(run_dir / "cancel.requested"),
    }
    request_file.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
    backend_root = Path(__file__).resolve().parents[2]
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            item for item in (str(backend_root), os.environ.get("PYTHONPATH", "")) if item
        ),
    }
    command = [
        sys.executable,
        "-m",
        "app.tools.x_reply_runner",
        operation,
        "--request-file",
        str(request_file),
        "--result-file",
        str(result_file),
    ]
    try:
        process_result = XAutoPostAdapter._run(
            command,
            backend_root,
            context,
            env=env,
            timeout_seconds=settings.reply_timeout_seconds,
            pid_file=run_dir / "reply_process.pid",
        )
        if not result_file.is_file():
            return {
                "success": False,
                "error_code": process_result.error_code or "BROWSER_RUNNER_FAILED",
                "message": process_result.message or "Selenium Runner did not return a result",
            }
        try:
            value = json.loads(result_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return {"success": False, "error_code": "BROWSER_RESULT_INVALID", "message": str(exc)}
        if not isinstance(value, dict):
            return {"success": False, "error_code": "BROWSER_RESULT_INVALID", "message": "Runner result must be an object"}
        return value
    finally:
        request_file.unlink(missing_ok=True)
        result_file.unlink(missing_ok=True)


class XAutoPostAdapter:
    definition_name = "x.post.generate"

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        blocked = _blocked(self.definition_name, context)
        if blocked:
            return blocked
        root = Path(settings.x_auto_post_root)
        role = str(params.get("role_id", "")).strip()
        if not role:
            return ToolResult(False, error_code="INVALID_PARAMS", message="role_id is required")
        command = [sys.executable, "-m", "app.cli", "create", "--role", role, "--now"]
        text = str(params.get("text", "")).strip()
        media = str(params.get("media", "auto"))
        if text:
            command.extend(["--text", text])
        if media in {"auto", "image", "video"}:
            command.extend(["--media", media])
        request_id = str(params.get("request_id") or context.request_id)
        command.extend(["--request-id", request_id])
        runtime_root = Path(settings.web_runtime_root).resolve() / "tasks" / request_id / "x-auto-post-runtime"
        env = {**os.environ, "X_AUTO_POST_RUNTIME_ROOT": str(runtime_root)}
        return self._run(command, root, context, env=env)

    @staticmethod
    def _run(
        command: list[str],
        cwd: Path,
        context: ToolContext,
        env: dict[str, str] | None = None,
        timeout_seconds: int | None = None,
        pid_file: Path | None = None,
    ) -> ToolResult:
        if not cwd.is_dir():
            return ToolResult(False, error_code="SOURCE_NOT_FOUND", message=str(cwd))
        try:
            if pid_file is None:
                completed = subprocess.run(
                    command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=timeout_seconds or settings.tool_timeout_seconds, check=False, env=env,
                )
                stdout, stderr, returncode = completed.stdout, completed.stderr, completed.returncode
            else:
                pid_file.parent.mkdir(parents=True, exist_ok=True)
                process = subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env)
                pid_file.write_text(str(process.pid), encoding="utf-8")
                try:
                    stdout, stderr = process.communicate(timeout=timeout_seconds or settings.tool_timeout_seconds)
                except subprocess.TimeoutExpired:
                    process.kill()
                    stdout, stderr = process.communicate()
                    return ToolResult(False, data={"command": command[1:]}, error_code="TOOL_TIMEOUT", message=f"Command timed out after {timeout_seconds or settings.tool_timeout_seconds} seconds")
                finally:
                    pid_file.unlink(missing_ok=True)
                returncode = process.returncode
        except subprocess.TimeoutExpired as exc:
            return ToolResult(False, error_code="TOOL_TIMEOUT", message=str(exc))
        except OSError as exc:
            return ToolResult(False, error_code="TOOL_START_FAILED", message=str(exc))
        output = "\n".join(part for part in (stdout, stderr) if part)
        fields = parse_key_values(output)
        return ToolResult(
            success=returncode == 0,
            data={"command": command[1:], "stdout": stdout[-4000:], "stderr": stderr[-4000:], **fields},
            error_code=None if returncode == 0 else "TOOL_EXIT_NONZERO",
            message=None if returncode == 0 else _tool_error_message(output),
            metrics={"returncode": returncode},
        )


class XAutoPostPublishAdapter(XAutoPostAdapter):
    definition_name = "x.post.publish"

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        if not context.dry_run and not context.approved:
            return ToolResult(False, error_code="APPROVAL_REQUIRED", message="Publish requires approval")
        blocked = _blocked(self.definition_name, context)
        if blocked:
            return blocked
        root = Path(settings.x_auto_post_root)
        task_id = str(params.get("task_id", "")).strip()
        run_dir = Path(settings.web_runtime_root).resolve() / "tasks" / context.request_id
        run_dir.mkdir(parents=True, exist_ok=True)
        post_runtime_root = run_dir / "x-auto-post-runtime"
        role_config: tempfile.TemporaryDirectory[str] | None = None
        env: dict[str, str] = {
            **os.environ,
            "X_AUTO_POST_RUNTIME_ROOT": str(post_runtime_root),
            "X_AUTO_POST_MODEL_BASE_URL": settings.llm_base_url.rstrip("/"),
            "X_AUTO_POST_MODEL_API_KEY": settings.llm_api_key.get_secret_value().strip(),
            "X_AUTO_POST_MODEL_NAME": settings.agent_content_model or settings.llm_model,
            "X_AUTO_POST_MODEL_MAX_TOKENS": str(settings.llm_max_tokens),
        }
        if not task_id:
            if params.get("role_region_missing"):
                return ToolResult(False, error_code="ROLE_REGION_MISSING", message="角色区域未配置，请先同步账号区域信息")
            role_id = str(params.get("role_id", "")).strip()
            if not role_id:
                return ToolResult(False, error_code="INVALID_PARAMS", message="role_id is required")
            media_type = str(params.get("media_type", "video")).strip().lower()
            if media_type not in {"video"}:
                return ToolResult(False, error_code="INVALID_PARAMS", message="Only video media is supported for automatic posting")
            try:
                source_roles = Path(str(params.get("web_role_config_path") or root / "config" / "roles.json"))
                payload = json.loads(source_roles.read_text(encoding="utf-8-sig"))
                roles = payload.get("roles", [])
                role = next((item for item in roles if str(item.get("roleId", "")).strip() == role_id), None)
                if not isinstance(role, dict):
                    return ToolResult(False, error_code="ROLE_NOT_FOUND", message=f"role {role_id} is not configured for posting")
                if not str(role.get("region", "")).strip():
                    return ToolResult(False, error_code="ROLE_REGION_MISSING", message="角色区域未配置，请先同步账号区域信息")
                role["enabled"] = True
                role_config = tempfile.TemporaryDirectory(prefix="web-post-role-")
                config_path = Path(role_config.name) / "roles.json"
                config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                env["X_AUTO_POST_ROLES_PATH"] = str(config_path)
            except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
                if role_config is not None:
                    role_config.cleanup()
                return ToolResult(False, error_code="ROLE_CONFIG_INVALID", message=str(exc))
            copy_text = str(params.get("text", params.get("body", ""))).strip()
            create_command = [
                sys.executable,
                "-m",
                "app.cli",
                "create",
                "--role",
                role_id,
                "--text",
                copy_text,
                "--media",
                media_type,
                "--now",
                "--request-id",
                context.request_id,
            ]
            created = self._run(create_command, root, context, env=env)
            if not created.success:
                role_config.cleanup()
                return created
            task_id = str(created.data.get("taskId", "")).strip()
            if not task_id:
                match = re.search(r"(?:^|\s)taskId=([^\s]+)", str(created.data.get("stdout", "")))
                task_id = match.group(1) if match else ""
            if not task_id:
                role_config.cleanup()
                return ToolResult(
                    False,
                    data={"create_result": created.data},
                    error_code="RESULT_UNCONFIRMED",
                    message="Post task creation did not return a task id",
                )
        post_state_path = run_dir / "post_execution.json"
        post_state_path.write_text(json.dumps({"external_task_id": task_id}, ensure_ascii=False), encoding="utf-8")
        command = [sys.executable, "-m", "app.cli", "run", "--task", task_id]
        if not context.dry_run:
            command.append("--live")
        try:
            result = self._run(command, root, context, env=env, timeout_seconds=settings.x_auto_post_timeout_seconds, pid_file=run_dir / "post_process.pid")
        finally:
            env.pop("X_AUTO_POST_MODEL_API_KEY", None)
        if not result.success and result.error_code == "TOOL_TIMEOUT":
            recovery = self._run(
                [sys.executable, "-m", "app.cli", "abandon", "--task", task_id],
                root,
                context,
                timeout_seconds=30,
            )
            result.data["timeout_recovery"] = recovery.data
        if role_config is not None:
            role_config.cleanup()
        output = f"{result.data.get('stdout', '')}\n{result.data.get('stderr', '')}"
        match = re.search(r"(?:^|\s)status=([A-Za-z0-9_]+)", output, re.IGNORECASE)
        reported_status = match.group(1).strip().lower() if match else ""
        result.data["external_task_id"] = task_id
        result.data["external_status"] = reported_status or None
        if result.success and reported_status in {"needs_review", "review"}:
            result.success = False
            result.error_code = "RESULT_UNCONFIRMED"
            result.message = "External publisher could not confirm the published post"
        elif result.success and reported_status in {"failed", "retry_scheduled"}:
            result.success = False
            result.error_code = "PUBLISH_FAILED"
            result.message = f"External publisher returned status {reported_status}"
        elif result.success and not context.dry_run and reported_status != "published":
            result.success = False
            result.error_code = "RESULT_UNCONFIRMED"
            result.message = "External publisher did not report a confirmed published status"
        return result


class MultiAccountReplyDraftAdapter:
    definition_name = "x.reply.draft"

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        blocked = _blocked(self.definition_name, context)
        if blocked:
            return blocked
        try:
            reply_input = dict(params)
            if "account_ids" not in reply_input and context.account_ids:
                reply_input["account_ids"] = list(context.account_ids)
            reply_params = validate_reply_params(reply_input)
        except (TypeError, ValueError) as exc:
            return ToolResult(False, error_code="INVALID_PARAMS", message=str(exc))
        profiles = [
            item
            for item in params.get("browser_profiles", [])
            if isinstance(item, dict) and str(item.get("account_id") or "") in reply_params["account_ids"]
        ]
        if not profiles:
            return ToolResult(False, error_code="BROWSER_PROFILE_NOT_BOUND", message="目标账号没有绑定可用的浏览器 Profile")
        try:
            candidate_limit = max(1, min(int(params.get("candidate_limit", params.get("daily_limit", 10))), 50))
            max_scrolls = max(1, min(int(params.get("max_scrolls", 5)), 20))
        except (TypeError, ValueError):
            return ToolResult(False, error_code="INVALID_PARAMS", message="扫描数量和滚动次数必须是整数")
        summary = _run_reply_browser_operation(
            "draft",
            {
                "browser_profiles": profiles,
                "candidate_limit": candidate_limit,
                "max_scrolls": max_scrolls,
                "schedule": {
                    "window_start": reply_params["window_start"],
                    "window_end": reply_params["window_end"],
                    "interval_min_seconds": reply_params["interval_min_seconds"],
                    "interval_max_seconds": reply_params["interval_max_seconds"],
                },
            },
            context,
        )
        return ToolResult(
            bool(summary.get("success")),
            data={"adapter": "selenium_cdp_reply_draft", **summary},
            error_code=summary.get("error_code"),
            message=summary.get("message"),
            metrics={"drafts": int(summary.get("draft_count", 0)), "accounts": len(profiles)},
        )


class MultiAccountReplyPublishAdapter:
    definition_name = "x.reply.publish"

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        if not context.approved:
            return ToolResult(False, error_code="APPROVAL_REQUIRED", message="Reply publishing requires approval")
        if context.dry_run:
            return ToolResult(False, error_code="LIVE_REQUIRED", message="Reply publishing cannot run in dry-run mode")
        blocked = _blocked(self.definition_name, context)
        if blocked:
            return blocked
        drafts = params.get("drafts")
        if not isinstance(drafts, list) or not drafts:
            return ToolResult(False, error_code="INVALID_PARAMS", message="drafts is required for reply publishing")
        account_ids = sorted({str(item.get("account_id", "")).strip() for item in drafts if isinstance(item, dict)})
        if (
            not account_ids
            or "" in account_ids
            or any(not ACCOUNT_ID_PATTERN.fullmatch(account_id) for account_id in account_ids)
        ):
            return ToolResult(False, error_code="INVALID_PARAMS", message="each draft requires account_id")
        for item in drafts:
            if (
                not isinstance(item, dict)
                or not str(item.get("target_post_id", "")).strip()
                or not str(item.get("url", "")).strip()
                or not str(item.get("english", "")).strip()
            ):
                return ToolResult(False, error_code="INVALID_PARAMS", message="each draft requires target_post_id, url and english")

        profiles = {
            str(item.get("account_id") or ""): item
            for item in params.get("browser_profiles", [])
            if isinstance(item, dict) and str(item.get("account_id") or "") in account_ids
        }
        missing_profiles = sorted(set(account_ids) - set(profiles))
        if missing_profiles:
            return ToolResult(False, error_code="BROWSER_PROFILE_NOT_BOUND", message=f"缺少浏览器 Profile：{', '.join(missing_profiles)}")
        summary = _run_reply_browser_operation(
            "publish",
            {"browser_profiles": list(profiles.values()), "drafts": drafts},
            context,
        )
        return ToolResult(
            bool(summary.get("success")),
            data={"adapter": "selenium_cdp_reply_publish", "draft_count": len(drafts), **summary},
            error_code=summary.get("error_code"),
            message=summary.get("message"),
            metrics={
                "drafts": len(drafts),
                "posted": int(summary.get("posted", 0)),
                "total": int(summary.get("total", len(drafts))),
                "accounts": len(account_ids),
                "published_drafts": summary.get("published", []),
            },
        )


class MultiAccountBrowserCollectAdapter:
    definition_name = "x.browser.collect"

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        blocked = _blocked(self.definition_name, context)
        if blocked:
            return blocked
        account_ids = params.get("account_ids", list(context.account_ids))
        if isinstance(account_ids, str):
            account_ids = [account_ids]
        if not isinstance(account_ids, list) or not account_ids:
            return ToolResult(False, error_code="INVALID_PARAMS", message="account_ids is required")
        try:
            max_scrolls = int(params.get("max_scrolls", 5))
            candidate_limit = int(params.get("candidate_limit", 10))
        except (TypeError, ValueError):
            return ToolResult(False, error_code="INVALID_PARAMS", message="collection limits must be integers")
        selected_ids = {str(item).strip() for item in account_ids}
        profiles = [
            item
            for item in params.get("browser_profiles", [])
            if isinstance(item, dict) and str(item.get("account_id") or "") in selected_ids
        ]
        if len(profiles) != len(selected_ids):
            return ToolResult(False, error_code="BROWSER_PROFILE_NOT_BOUND", message="一个或多个账号没有绑定浏览器 Profile")
        summary = _run_reply_browser_operation(
            "collect",
            {"browser_profiles": profiles, "max_scrolls": max_scrolls, "candidate_limit": candidate_limit},
            context,
        )
        result = ToolResult(
            bool(summary.get("success")),
            data={"adapter": "selenium_cdp_collect", "collection": summary},
            error_code=summary.get("error_code"),
            message=summary.get("message"),
            metrics={"accounts": len(account_ids), "candidates": int(summary.get("candidate_count", 0))},
        )
        if not result.success and not result.error_code:
            result.error_code = "COLLECTION_FAILED"
            result.message = "One or more account scans failed"
        return result


class XAutoEngagementAdapter:
    """Run one bounded session through the existing engagement Runner.

    The legacy runner owns browser automation, profile locking and daily state.
    This adapter only creates a task-scoped settings snapshot and translates
    the result into the unified ToolResult contract.
    """

    definition_name = "x.engagement.run"

    _SETTING_KEYS: ClassVar[dict[str, str]] = {
        "window_start": "sessionWindowStart",
        "window_end": "sessionWindowEnd",
        "sessions_per_day_min": "sessionsPerDayMin",
        "sessions_per_day_max": "sessionsPerDayMax",
        "session_duration_min_seconds": "sessionDurationMinSeconds",
        "session_duration_max_seconds": "sessionDurationMaxSeconds",
        "scrolls_per_session_min": "scrollsPerSessionMin",
        "scrolls_per_session_max": "scrollsPerSessionMax",
        "dwell_min_seconds": "dwellMinSeconds",
        "dwell_max_seconds": "dwellMaxSeconds",
        "daily_like_limit": "dailyLikeLimit",
        "max_likes_per_session": "maxLikesPerSession",
        "like_probability": "likeProbability",
        "excluded_text_patterns": "excludedTextPatterns",
    }
    _PLAN_KEYS: ClassVar[dict[str, str]] = {
        "open_detail_probability": "openDetailProbability",
        "follow_enabled": "followEnabled",
        "follow_probability": "followProbability",
        "daily_follow_limit": "dailyFollowLimit",
    }

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        if not context.dry_run and not context.approved:
            return ToolResult(False, error_code="APPROVAL_REQUIRED", message="Engagement live mode requires approval")
        blocked = _blocked(self.definition_name, context)
        if blocked:
            return blocked

        account_ids = params.get("account_ids", params.get("account_id", list(context.account_ids)))
        if isinstance(account_ids, str):
            account_ids = [account_ids]
        if not isinstance(account_ids, list):
            return ToolResult(False, error_code="INVALID_PARAMS", message="account_ids must be a list")
        account_ids = [str(item).strip() for item in account_ids if str(item).strip()]
        if not account_ids:
            return ToolResult(False, error_code="INVALID_PARAMS", message="account_ids is required")
        range_fields = (
            ("sessions_per_day_min", "sessions_per_day_max"),
            ("session_duration_min_seconds", "session_duration_max_seconds"),
            ("scrolls_per_session_min", "scrolls_per_session_max"),
            ("dwell_min_seconds", "dwell_max_seconds"),
        )
        try:
            for minimum_name, maximum_name in range_fields:
                if minimum_name not in params and maximum_name not in params:
                    continue
                minimum = int(params.get(minimum_name, params.get(maximum_name, 0)))
                maximum = int(params.get(maximum_name, minimum))
                if minimum < 0 or maximum < minimum:
                    raise ValueError(f"{minimum_name}/{maximum_name} range is invalid")
            for field_name in ("daily_like_limit", "max_likes_per_session", "daily_follow_limit"):
                if field_name in params and int(params[field_name]) < 0:
                    raise ValueError(f"{field_name} cannot be negative")
            for field_name in ("like_probability", "open_detail_probability", "follow_probability"):
                if field_name in params and not 0 <= float(params[field_name]) <= 1:
                    raise ValueError(f"{field_name} must be between 0 and 1")
        except (TypeError, ValueError) as exc:
            return ToolResult(False, error_code="INVALID_PARAMS", message=str(exc))

        root = Path(_expand_path(settings.engagement_root))
        settings_path = Path(_expand_path(settings.engagement_settings_path))
        if not root.is_dir():
            return ToolResult(False, error_code="SOURCE_NOT_FOUND", message=str(root))
        if not settings_path.is_file():
            return ToolResult(False, error_code="SOURCE_NOT_FOUND", message=str(settings_path))
        try:
            with settings_path.open(encoding="utf-8-sig") as handle:
                runner_settings = json.load(handle)
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            return ToolResult(False, error_code="CONFIG_INVALID", message=str(exc))
        if not isinstance(runner_settings, dict):
            return ToolResult(False, error_code="CONFIG_INVALID", message="engagement settings must be an object")

        # The runner resolves its account registry relative to its own root;
        # use the unified configured registry explicitly for this invocation.
        account_registry_path = str(params.get("account_registry_path") or "").strip()
        if not account_registry_path:
            return ToolResult(False, error_code="WEB_ACCOUNT_REGISTRY_MISSING", message="Web task account registry is missing")
        runner_settings["accountRegistryPath"] = account_registry_path
        runner_settings["bitBrowserApiUrl"] = settings.bitbrowser_api_url
        if not context.dry_run:
            configured_live_ids = {
                str(item).strip()
                for item in runner_settings.get("liveAllowedAccountIds", [])
                if str(item).strip()
            }
            requested_live_ids = {str(item).strip() for item in account_ids if str(item).strip()}
            if configured_live_ids:
                denied_live_ids = sorted(requested_live_ids - configured_live_ids)
                if denied_live_ids:
                    return ToolResult(
                        False,
                        error_code="LIVE_ACCOUNT_NOT_APPROVED",
                        message=f"Live mode is not approved for: {', '.join(denied_live_ids)}",
                    )
            else:
                # The Web task approval and browser-profile gate are the
                # approval boundary for unified tasks. Keep this override in
                # the task-local settings snapshot; standalone runs still
                # require an explicit allowlist in config/settings.json.
                runner_settings["liveAllowedAccountIds"] = sorted(requested_live_ids)
        if "daily_like_limit" not in params:
            runner_settings["dailyLikeLimit"] = settings.default_daily_like_limit
        if "max_likes_per_session" not in params:
            runner_settings["maxLikesPerSession"] = settings.default_daily_like_limit
        for source_key, target_key in self._SETTING_KEYS.items():
            if source_key in params and params[source_key] not in (None, ""):
                runner_settings[target_key] = params[source_key]
        plan = dict(runner_settings.get("engagementPlan") or {})
        for source_key, target_key in self._PLAN_KEYS.items():
            if source_key in params and params[source_key] not in (None, ""):
                plan[target_key] = params[source_key]
        if params.get("follow_enabled") and "daily_follow_limit" not in params:
            plan["dailyFollowLimit"] = settings.default_daily_like_limit
        if plan:
            runner_settings["engagementPlan"] = plan
        if isinstance(params.get("excluded_text_patterns"), str):
            runner_settings["excludedTextPatterns"] = [
                item.strip() for item in str(params["excluded_text_patterns"]).split(",") if item.strip()
            ]

        python_exe = _expand_path(settings.engagement_python_path).strip() or sys.executable
        wrapper = Path(__file__).with_name("web_engagement_runner.py")
        web_runtime_root = str(params.get("web_runtime_root") or (Path(settings.web_runtime_root).resolve() / "tasks" / context.request_id / "runtime"))
        web_profile_lock_root = str(params.get("web_profile_lock_root") or (Path(settings.web_runtime_root).resolve() / "tasks" / context.request_id / "profile-locks"))
        web_overrides = Path(web_runtime_root).parent / "account_overrides.json"
        web_overrides.parent.mkdir(parents=True, exist_ok=True)
        web_overrides.write_text('{"accounts": {}}', encoding="utf-8")
        try:
            with tempfile.TemporaryDirectory(prefix="x-engagement-") as temp_dir:
                task_settings = Path(temp_dir) / "settings.json"
                task_settings.write_text(json.dumps(runner_settings, ensure_ascii=False), encoding="utf-8")
                command = [
                    python_exe,
                    str(wrapper),
                    "--runner",
                    str(root / "app" / "runner.py"),
                    "--runtime-root",
                    web_runtime_root,
                    "--profile-lock-root",
                    web_profile_lock_root,
                    "--overrides",
                    str(web_overrides),
                    "--registry",
                    account_registry_path,
                    "--single-session",
                    "--task-id",
                    context.request_id,
                    "--settings-file",
                    str(task_settings),
                ]
                for account_id in account_ids:
                    command.extend(["--account", account_id])
                if not context.dry_run:
                    command.append("--live")
                # Keep the runner task-scoped so the Web cancellation endpoint
                # can stop a live engagement session without touching Celery.
                result = XAutoPostAdapter._run(
                    command,
                    root,
                    context,
                    pid_file=Path(web_runtime_root).parent / "engagement_process.pid",
                )
        except OSError as exc:
            return ToolResult(False, error_code="TEMP_FILE_FAILED", message=str(exc))

        stdout = str(result.data.get("stdout", ""))
        stderr = str(result.data.get("stderr", ""))
        totals = {"seen": 0, "liked": 0, "would_like": 0}
        per_account: list[dict[str, Any]] = []
        pattern = re.compile(r"(?P<account>[^:\s]+):\s+seen=(?P<seen>\d+)\s+liked=(?P<liked>\d+)\s+wouldLike=(?P<would_like>\d+)")
        for match in pattern.finditer(stdout):
            row = {
                "account_id": match.group("account"),
                "seen": int(match.group("seen")),
                "liked": int(match.group("liked")),
                "would_like": int(match.group("would_like")),
            }
            per_account.append(row)
            for key in totals:
                totals[key] += row[key]
        result.data.update({"adapter": "x-auto-engagement", "accounts": per_account})
        result.metrics.update({"accounts": len(account_ids), **totals})
        failed_accounts = re.findall(r"^([^:\s]+):\s+failed:", f"{stdout}\n{stderr}", re.MULTILINE)
        if failed_accounts and result.success:
            result.success = False
            result.error_code = "PARTIAL_SUCCESS" if per_account else "ENGAGEMENT_FAILED"
            result.message = f"Engagement failed for account(s): {', '.join(failed_accounts[:10])}"
            result.data["failed_accounts"] = failed_accounts
        if result.success and not per_account and stdout.strip():
            result.data["unparsed_output"] = stdout[-2000:]
        if not result.success and not result.message:
            result.message = stderr[-1000:] or "Engagement runner failed"
        return result


class ImageVisionAdapter:
    definition_name = "media.image.analyze"

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        blocked = _blocked(self.definition_name, context)
        if blocked:
            return blocked
        image_url = str(params.get("image_url", "")).strip()
        prompt = str(params.get("prompt", "Describe this image for an operations analyst.")).strip()
        if not image_url:
            return ToolResult(False, error_code="INVALID_PARAMS", message="image_url is required")
        if len(prompt) > 2000:
            return ToolResult(False, error_code="INVALID_PARAMS", message="prompt is too long")
        try:
            result = get_vision_client().analyze_url(image_url, prompt)
        except VisionClientError as exc:
            code = "MODEL_UNAVAILABLE" if "not configured" in str(exc) else "VISION_FAILED"
            return ToolResult(False, error_code=code, message=str(exc))
        return ToolResult(
            True,
            data={"description": result.description, "tags": result.tags, "risk_flags": result.risk_flags},
            metrics={"images": 1},
        )


def enrich_publish_result(result: ToolResult) -> ToolResult:
    output = f"{result.data.get('stdout', '')}\n{result.data.get('stderr', '')}"
    match = re.search(r"POSTING COMPLETE:\s*(\d+)\s*/\s*(\d+)\s+repl(?:y|ies) posted", output, re.IGNORECASE)
    if match:
        posted, total = int(match.group(1)), int(match.group(2))
        result.metrics.update({"posted": posted, "total": total})
        result.data["published"] = posted
        result.data["total"] = total
        if posted < total:
            result.success = False
            result.error_code = "PARTIAL_SUCCESS"
            result.message = f"Only {posted}/{total} replies were confirmed"
    return result


def _expand_path(value: str) -> str:
    """Expand placeholders and default child tools to the active Conda interpreter."""
    expanded = os_path.expandvars(value).strip()
    return expanded or sys.executable


def load_reply_drafts(
    runtime_root: Path,
    account_ids: list[str],
    *,
    minimum_mtime: float = 0,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Read only current, non-sensitive draft fields from per-account runtime files."""
    if account_ids:
        requested = account_ids
    elif runtime_root.is_dir():
        requested = [item.name for item in runtime_root.iterdir() if item.is_dir()]
    else:
        requested = []
    drafts: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for account_id in requested:
        path = runtime_root / str(account_id) / "state" / "drafts.json"
        try:
            if not path.is_file() or path.stat().st_mtime < minimum_mtime:
                continue
            with path.open(encoding="utf-8-sig") as handle:
                payload = json.load(handle)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(payload, list):
            continue
        account_count = 0
        for raw in payload:
            if not isinstance(raw, dict):
                continue
            draft_id = str(raw.get("id", "") or "").strip()
            english = str(raw.get("english", "") or "").strip()
            if not draft_id or not english:
                continue
            drafts.append(
                {
                    "account_id": str(account_id),
                    "target_post_id": draft_id,
                    "url": str(raw.get("url", "") or "")[:500],
                    "author_name": str(raw.get("authorName", "") or "")[:160],
                    "author_handle": str(raw.get("authorHandle", "") or "")[:120],
                    "english": english[:10000],
                    "chinese": str(raw.get("chinese", "") or "")[:10000],
                    "attach_photo": bool(raw.get("attachPhoto", False)),
                }
            )
            account_count += 1
        if account_count:
            counts[str(account_id)] = account_count
    return drafts, counts


class ReadOnlyUnavailableAdapter:
    """Explicit boundary for browser-only analysis until it has a data adapter."""

    def __init__(self, definition_name: str):
        self.definition_name = definition_name

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        _ = params, context
        return ToolResult(
            False,
            error_code="ADAPTER_PENDING",
            message=f"A structured data adapter is pending for {self.definition_name}",
        )


def _metric(item: dict[str, Any], *keys: str) -> int:
    for key in keys:
        value = item.get(key)
        if value in (None, ""):
            continue
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            continue
    return 0


class StructuredCompetitorAdapter:
    """Aggregate the normalized post shape emitted by the existing extension."""

    definition_name = "x.competitor.analyze"

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        _ = context
        items = params.get("items")
        if not isinstance(items, list):
            return ToolResult(False, error_code="INVALID_PARAMS", message="items must be a list")
        normalized: list[dict[str, Any]] = []
        totals = {"likes": 0, "replies": 0, "reposts": 0, "views": 0, "engagement": 0}
        by_day: dict[str, int] = {}
        for index, raw in enumerate(items):
            if not isinstance(raw, dict):
                continue
            likes = _metric(raw, "likeCount", "likes", "like_count")
            replies = _metric(raw, "replyCount", "replies", "reply_count")
            reposts = _metric(raw, "repostCount", "reposts", "repost_count")
            views = _metric(raw, "viewCount", "views", "view_count")
            engagement = likes + replies + reposts
            timestamp = str(raw.get("timestamp", raw.get("createdAt", "")) or "")
            day = timestamp[:10] if len(timestamp) >= 10 else "unknown"
            by_day[day] = by_day.get(day, 0) + engagement
            for key, value in (("likes", likes), ("replies", replies), ("reposts", reposts), ("views", views), ("engagement", engagement)):
                totals[key] += value
            normalized.append({
                "id": str(raw.get("id", raw.get("tweetId", index))),
                "account_id": str(raw.get("account_id", raw.get("accountId", "")) or ""),
                "author": str(raw.get("authorHandle", raw.get("author", ""))),
                "text": str(raw.get("text", ""))[:500],
                "timestamp": timestamp,
                "likes": likes,
                "replies": replies,
                "reposts": reposts,
                "views": views,
                "engagement": engagement,
            })
        normalized.sort(key=lambda item: (item["engagement"], item["views"]), reverse=True)
        return ToolResult(
            True,
            data={"count": len(normalized), "totals": totals, "by_day": by_day, "top_posts": normalized[:10]},
            metrics={"items": len(normalized), "engagement": totals["engagement"]},
        )


class StructuredEngagementAdapter(StructuredCompetitorAdapter):
    """Aggregate interaction events using the same normalized metric contract."""

    definition_name = "x.engagement.analyze"

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        result = super().execute({"items": params.get("events", params.get("items", []))}, context)
        if result.success:
            result.data["event_count"] = result.data.pop("count", 0)
        return result


class StructuredMainPostAdapter(StructuredCompetitorAdapter):
    definition_name = "x.main_post.analyze"


class StructuredReplyAdapter(StructuredCompetitorAdapter):
    definition_name = "x.reply.analyze"

    def execute(self, params: dict[str, Any], context: ToolContext) -> ToolResult:
        return super().execute({"items": params.get("replies", params.get("items", []))}, context)


ADAPTERS: dict[str, Any] = {
    "x.post.generate": XAutoPostAdapter(),
    "x.post.publish": XAutoPostPublishAdapter(),
    "x.reply.draft": MultiAccountReplyDraftAdapter(),
    "x.reply.publish": MultiAccountReplyPublishAdapter(),
    "x.browser.collect": MultiAccountBrowserCollectAdapter(),
    "x.engagement.run": XAutoEngagementAdapter(),
    "media.image.analyze": ImageVisionAdapter(),
    "x.engagement.analyze": StructuredEngagementAdapter(),
    "x.competitor.analyze": StructuredCompetitorAdapter(),
    "x.main_post.analyze": StructuredMainPostAdapter(),
    "x.reply.analyze": StructuredReplyAdapter(),
}


def execute_registered_tool(name: str, params: dict[str, Any], context: ToolContext) -> ToolResult:
    adapter = ADAPTERS.get(name)
    if adapter is None:
        return ToolResult(False, error_code="TOOL_NOT_REGISTERED", message=name)
    return adapter.execute(params, context)
