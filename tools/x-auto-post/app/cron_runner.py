"""One scheduling and recovery pass for X auto posting."""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.copy_generator import generate_copy
from app.json_store import read_json, write_json
from app.material_client import discover_materials
from app.material_selector import select_material
from app.post_worker import execute_task
from app.region_config import apply_region_defaults
from app.roles import get_enabled_role, is_enabled, load_roles
from app.scheduler import next_publish_time
from app.task_manager import TaskManager


ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOT = Path(os.environ.get("X_AUTO_POST_RUNTIME_ROOT", str(ROOT / "runtime"))).expanduser()
TASK_REGISTRY = Path(os.environ.get("X_AUTO_POST_TASK_REGISTRY", str(RUNTIME_ROOT / "unified_tasks.json")))
TASK_EVENT_ROOT = Path(os.environ.get("X_AUTO_POST_TASK_EVENT_ROOT", str(RUNTIME_ROOT / "tasks")))


def append_task_event(task_id: str, event: str, message: str, **details: object) -> None:
    """Record scheduler lifecycle events for the unified task detail view."""
    event_path = TASK_EVENT_ROOT / task_id / "events.jsonl"
    event_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"ts": datetime.now().astimezone().isoformat(), "event": event, "message": message, **details}
    with event_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def enabled_post_tasks() -> dict[str, dict] | None:
    if not TASK_REGISTRY.is_file():
        return None
    payload = read_json(TASK_REGISTRY, {"tasks": []})
    tasks = payload.get("tasks", [])
    if not isinstance(tasks, list):
        raise ValueError("unified tasks.json: tasks must be an array")
    return {
        str(item["roleId"]): item
        for item in tasks
        if item.get("type") == "post" and item.get("enabled") is True and item.get("roleId")
    }


def apply_task_schedule(role: dict, task: dict) -> dict:
    """Overlay a unified task's independent schedule without mutating roles.json data."""
    result = dict(role)
    schedule = task.get("schedule") or {}
    if not isinstance(schedule, dict):
        raise ValueError(f"schedule for task {task.get('taskId')} must be an object")
    start = schedule.get("windowStart")
    end = schedule.get("windowEnd")
    if start and end:
        result["postWindow"] = {"start": str(start), "end": str(end)}
    if schedule.get("dailyLimit") is not None:
        result["dailyPostLimit"] = int(schedule["dailyLimit"])
    return result


def role_window_key(role: dict, now_utc: datetime, schedule_timezone: str) -> str | None:
    zone = ZoneInfo(schedule_timezone)
    local_now = now_utc.astimezone(zone)
    window = role["postWindow"]
    start = time.fromisoformat(window["start"])
    end = time.fromisoformat(window["end"])
    if next_publish_time(now_utc, schedule_timezone, window["start"], window["end"]) != now_utc:
        return None
    posting_date = local_now.date() - timedelta(days=1) if end <= start and local_now.time() < end else local_now.date()
    return f"{role['roleId']}-{posting_date.isoformat()}-{window['start']}-{window['end']}"


def published_count_for_day(tasks: list[dict], role_id: str, now_utc: datetime, schedule_timezone: str) -> int:
    today = now_utc.astimezone(ZoneInfo(schedule_timezone)).date()
    count = 0
    for task in tasks:
        if str(task.get("roleId")) != str(role_id) or task.get("status") != "published":
            continue
        try:
            if datetime.fromisoformat(str(task.get("updatedAt", ""))).astimezone(ZoneInfo(schedule_timezone)).date() == today:
                count += 1
        except ValueError:
            continue
    return count


def _run_due_tasks(manager: TaskManager, roles: dict, settings: dict, now: datetime, live: bool, check_only: bool, task_ids: dict[str, str]) -> list[dict]:
    results: list[dict] = []
    claimed_roles: set[str] = set()
    for task in manager.due_tasks(now):
        role_id = str(task.get("roleId", ""))
        if role_id in claimed_roles:
            continue
        configured = roles.get(role_id)
        if not configured or not is_enabled(configured):
            results.append({"taskId": task["taskId"], "roleId": role_id, "action": "due_task_skipped_disabled"})
            continue
        claimed_roles.add(role_id)
        if check_only:
            results.append({"taskId": task["taskId"], "roleId": role_id, "action": "would_execute_due"})
            continue
        try:
            task_id = task_ids.get(role_id)
            if task_id:
                append_task_event(task_id, "execution_started", "开始执行待发布任务", postTaskId=task["taskId"])
            role = apply_region_defaults(get_enabled_role(roles, role_id), ROOT / "config" / "region_windows.json")
            result = execute_task(task, role, settings, manager, live=live)
            if task_id:
                append_task_event(task_id, "execution_finished", "待发布任务执行结束", postTaskId=task["taskId"], status=result["status"])
            results.append({"taskId": task["taskId"], "roleId": role_id, "action": "executed_due", "status": result["status"]})
        except Exception as error:
            task_id = task_ids.get(role_id)
            if task_id:
                append_task_event(task_id, "execution_failed", "待发布任务执行失败", error=str(error))
            results.append({"taskId": task["taskId"], "roleId": role_id, "action": "due_task_failed", "error": str(error)})
    return results


def run_once(live: bool, check_only: bool = False) -> dict:
    settings = read_json(ROOT / "config" / "settings.json", {})
    roles = load_roles(ROOT / "config" / "roles.json")
    enabled_tasks = enabled_post_tasks()
    enabled_task_roles = None if enabled_tasks is None else set(enabled_tasks)
    task_ids = {} if enabled_tasks is None else {role_id: str(task["taskId"]) for role_id, task in enabled_tasks.items()}
    if enabled_tasks is not None:
        roles = {
            role_id: {
                **apply_task_schedule(role, enabled_tasks[role_id]),
                # A unified enabled task is authoritative over the legacy
                # role-level switch. This keeps per-task pause/resume intact.
                "enabled": True,
            }
            if role_id in enabled_tasks
            else role
            for role_id, role in roles.items()
        }
    manager = TaskManager(RUNTIME_ROOT)
    now = datetime.now(timezone.utc)
    schedule_timezone = str(settings.get("scheduleTimezone", "Asia/Shanghai"))
    summary = {"timestamp": now.isoformat(), "live": live, "checkOnly": check_only, "recovered": [], "due": [], "roles": [], "started": []}
    if not check_only:
        summary["recovered"] = [task["taskId"] for task in manager.recover_stale_active_tasks(now, int(settings.get("executionTimeoutMinutes", 20)))]
    summary["due"] = _run_due_tasks(manager, roles, settings, now, live, check_only, task_ids)
    summary["started"].extend(item["taskId"] for item in summary["due"] if item.get("action") == "executed_due")

    for role_id, configured_role in roles.items():
        if enabled_task_roles is not None and role_id not in enabled_task_roles:
            summary["roles"].append({"roleId": role_id, "roleName": configured_role.get("roleName", ""), "action": "task_paused"})
            continue
        if not is_enabled(configured_role):
            summary["roles"].append({"roleId": role_id, "roleName": configured_role.get("roleName", ""), "action": "disabled"})
            continue
        try:
            role = apply_region_defaults(get_enabled_role(roles, role_id), ROOT / "config" / "region_windows.json")
            window_key = role_window_key(role, now, schedule_timezone)
            entry = {"roleId": role_id, "roleName": role.get("roleName", ""), "windowKey": window_key}
            summary["roles"].append(entry)
            if not window_key:
                entry["action"] = "outside_window"
                continue
            daily_limit = min(int(role.get("dailyPostLimit", 1)), int(settings.get("dailyPostLimit", 1)))
            entry["publishedToday"] = published_count_for_day(manager.tasks(), role_id, now, schedule_timezone)
            entry["dailyLimit"] = daily_limit
            if entry["publishedToday"] >= daily_limit:
                entry["action"] = "daily_limit_reached"
                continue
            existing = next((task for task in manager.tasks() if task.get("windowKey") == window_key or str(task.get("requestId", "")).startswith(f"cron-{window_key}")), None)
            if existing:
                entry.update({"action": "window_task_exists", "taskId": existing["taskId"], "status": existing.get("status")})
                continue
            if check_only:
                entry["action"] = "would_create_window_task"
                continue
            materials = discover_materials(role, ROOT.parent)
            material = select_material(materials, manager.used_ids(role_id), "video")
            task = manager.create(role_id, material, generate_copy(role, material, manager.published_texts(role_id)), now, request_id=f"cron-{window_key}", window_key=window_key, max_attempts=int(settings.get("maxPublishAttempts", 2)))
            unified_task_id = task_ids.get(role_id)
            if unified_task_id:
                append_task_event(unified_task_id, "execution_started", "开始执行发布窗口任务", postTaskId=task["taskId"])
            result = execute_task(task, role, settings, manager, live=live)
            if unified_task_id:
                append_task_event(unified_task_id, "execution_finished", "发布窗口任务执行结束", postTaskId=task["taskId"], status=result["status"])
            entry.update({"action": "executed_window_task", "taskId": task["taskId"], "status": result["status"]})
            summary["started"].append(task["taskId"])
        except Exception as error:
            unified_task_id = task_ids.get(role_id)
            if unified_task_id:
                append_task_event(unified_task_id, "execution_failed", "发布窗口任务执行失败", error=str(error))
            summary["roles"].append({"roleId": role_id, "roleName": configured_role.get("roleName", ""), "action": "failed", "error": str(error)})
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one X auto-post scheduling pass")
    parser.add_argument("--live", action="store_true", help="allow actual X publishing")
    parser.add_argument("--check", action="store_true", help="report eligibility without creating or executing tasks")
    parser.add_argument("--pid-file", default="")
    parser.add_argument("--cron-status-path", default="")
    args = parser.parse_args()
    try:
        result = run_once(live=args.live, check_only=args.check)
        write_json(ROOT / "runtime" / "cron" / "last_run.json", result)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if not any(item.get("action") == "failed" for item in result["roles"]) else 1
    finally:
        if args.pid_file:
            Path(args.pid_file).unlink(missing_ok=True)
        if args.cron_status_path:
            write_json(Path(args.cron_status_path), {"ok": True, "action": "finished", "timestamp": datetime.now().astimezone().isoformat()})


if __name__ == "__main__":
    raise SystemExit(main())
