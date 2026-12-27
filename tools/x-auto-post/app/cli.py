from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
import os

from app.copy_generator import generate_copy
from app.json_store import read_json
from app.material_client import discover_materials
from app.material_selector import select_material
from app.post_worker import execute_task
from app.region_config import apply_region_defaults
from app.roles import get_enabled_role, load_roles
from app.scheduler import next_publish_time
from app.task_manager import TaskManager


ROOT = Path(__file__).resolve().parents[1]


def runtime_path() -> Path:
    configured = os.environ.get("X_AUTO_POST_RUNTIME_ROOT", "").strip()
    return Path(configured).expanduser() if configured else ROOT / "runtime"


def roles_path() -> Path:
    configured = os.environ.get("X_AUTO_POST_ROLES_PATH", "").strip()
    return Path(configured) if configured else ROOT / "config" / "roles.json"


def create_task(args: argparse.Namespace) -> None:
    settings = read_json(ROOT / "config" / "settings.json", {})
    roles = load_roles(roles_path())
    role = apply_region_defaults(get_enabled_role(roles, args.role), ROOT / "config" / "region_windows.json")
    manager = TaskManager(runtime_path())
    materials = discover_materials(role, ROOT.parent)
    material = select_material(materials, manager.used_ids(args.role), args.media)
    text = args.text.strip() if args.text else generate_copy(role, material, manager.published_texts(args.role))
    if args.now:
        scheduled = datetime.now(timezone.utc)
    else:
        window = role.get("postWindow", {})
        scheduled = next_publish_time(datetime.now(timezone.utc), str(settings.get("scheduleTimezone", role["timezone"])), window["start"], window["end"])
    task = manager.create(args.role, material, text, scheduled, args.request_id)
    print(f"taskId={task['taskId']} status={task['status']} scheduledAt={task['scheduledAt']} material={material['name']}")


def list_tasks(_: argparse.Namespace) -> None:
    for task in TaskManager(runtime_path()).tasks():
        print(f"{task['taskId']}  {task['status']:18} role={task['roleId']} at={task['scheduledAt']}")


def run_task(args: argparse.Namespace) -> None:
    manager = TaskManager(runtime_path())
    task = next((item for item in manager.tasks() if item.get("taskId") == args.task), None)
    if not task:
        raise SystemExit(f"unknown taskId: {args.task}")
    if task.get("status") not in {"scheduled", "retry_scheduled"}:
        raise SystemExit(f"task {args.task} cannot run from status {task.get('status')}")
    roles = load_roles(roles_path())
    role = apply_region_defaults(get_enabled_role(roles, task["roleId"]), ROOT / "config" / "region_windows.json")
    settings = read_json(ROOT / "config" / "settings.json", {})
    result = execute_task(task, role, settings, manager, live=bool(args.live))
    print(f"taskId={result['taskId']} status={result['status']} error={result.get('error', '')}")


def run_due_tasks(args: argparse.Namespace) -> None:
    manager = TaskManager(runtime_path())
    now = datetime.now(timezone.utc)
    scheduled = [
        task for task in manager.tasks()
        if task.get("status") in {"scheduled", "retry_scheduled"} and datetime.fromisoformat(task.get("nextAttemptAt", task["scheduledAt"])).astimezone(timezone.utc) <= now
    ]
    due_by_role: dict[str, dict] = {}
    for task in sorted(scheduled, key=lambda item: item["scheduledAt"]):
        due_by_role.setdefault(str(task["roleId"]), task)
    due = list(due_by_role.values())
    if not due:
        print("No due tasks.")
        return
    roles = load_roles(roles_path())
    settings = read_json(ROOT / "config" / "settings.json", {})

    def execute(task: dict) -> dict:
        role = apply_region_defaults(get_enabled_role(roles, task["roleId"]), ROOT / "config" / "region_windows.json")
        return execute_task(task, role, settings, manager, live=bool(args.live))

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = [pool.submit(execute, task) for task in due]
        for future in as_completed(futures):
            try:
                result = future.result()
                print(f"taskId={result['taskId']} status={result['status']} error={result.get('error', '')}")
            except Exception as error:
                print(f"taskId=unknown status=failed error={error}")


def retry_task(args: argparse.Namespace) -> None:
    task = TaskManager(runtime_path()).manual_retry(args.task)
    print(f"taskId={task['taskId']} status={task['status']} nextAttemptAt={task['nextAttemptAt']}")


def cancel_task(args: argparse.Namespace) -> None:
    task = TaskManager(runtime_path()).cancel(args.task, args.reason)
    print(f"taskId={task['taskId']} status={task['status']}")


def abandon_task(args: argparse.Namespace) -> None:
    """Release a task left active after its controlling process timed out."""
    manager = TaskManager(runtime_path())
    task = manager.task(args.task)
    if not task:
        raise SystemExit(f"unknown taskId: {args.task}")
    if task.get("status") in {"browser_starting", "composing", "uploading", "publishing"}:
        task = manager.update(args.task, "failed", failureStage="controller_timeout", error=args.reason)
    print(f"taskId={task['taskId']} status={task['status']}")


def confirm_task(args: argparse.Namespace) -> None:
    task = TaskManager(runtime_path()).confirm_manual_publish(args.task, args.note)
    print(f"taskId={task['taskId']} status={task['status']} confirmation={task['confirmation']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Local multi-role X auto-posting")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="create a role posting task")
    create.add_argument("--role", required=True)
    create.add_argument("--text", default="")
    create.add_argument("--media", choices=["auto", "image", "video"], default="auto")
    create.add_argument("--now", action="store_true")
    create.add_argument("--request-id", default="")
    create.set_defaults(handler=create_task)
    listing = commands.add_parser("list", help="list local tasks")
    listing.set_defaults(handler=list_tasks)
    run = commands.add_parser("run", help="open a task in its bound browser")
    run.add_argument("--task", required=True)
    run.add_argument("--live", action="store_true", help="allow the final X publish click")
    run.set_defaults(handler=run_task)
    due = commands.add_parser("run-due", help="run all due role tasks concurrently")
    due.add_argument("--workers", type=int, default=2)
    due.add_argument("--live", action="store_true", help="allow final X publish clicks")
    due.set_defaults(handler=run_due_tasks)
    retry = commands.add_parser("retry", help="manually requeue a failed or review task")
    retry.add_argument("--task", required=True)
    retry.set_defaults(handler=retry_task)
    cancel = commands.add_parser("cancel", help="cancel a scheduled or retry task")
    cancel.add_argument("--task", required=True)
    cancel.add_argument("--reason", default="Cancelled by operator.")
    cancel.set_defaults(handler=cancel_task)
    abandon = commands.add_parser("abandon", help="release an active task after controller timeout")
    abandon.add_argument("--task", required=True)
    abandon.add_argument("--reason", default="The Web controller timed out before the browser task completed.")
    abandon.set_defaults(handler=abandon_task)
    confirm = commands.add_parser("confirm", help="mark a review task as manually verified published")
    confirm.add_argument("--task", required=True)
    confirm.add_argument("--note", default="Manually verified on X.")
    confirm.set_defaults(handler=confirm_task)
    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    main()
