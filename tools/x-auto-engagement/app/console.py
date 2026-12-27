"""Small CMD-compatible operator console for engagement planning and controls."""

from __future__ import annotations

import subprocess
import sys
from collections import Counter
from pathlib import Path

from app.json_store import read_json
from app.runner import SETTINGS_PATH, load_accounts
from app.scheduler import control_state, save_control, schedule_data, update_task, validate_settings


ROOT = Path(__file__).resolve().parents[1]


def status() -> None:
    settings = read_json(SETTINGS_PATH, {})
    accounts = load_accounts(settings, [])
    plan = schedule_data()
    counts = Counter(str(task.get("status", "unknown")) for task in plan["tasks"])
    control = control_state()
    print("\nX AUTO ENGAGEMENT")
    print(f"Mode: {'LIVE ENABLED' if settings.get('allowLive') else 'DRY-RUN'}")
    print(f"Accounts: {len(accounts)} | Global pause: {'YES' if control['paused'] else 'NO'} | Account pauses: {len(control['pausedAccounts'])}")
    print(f"Plan date: {plan.get('date', '--')} | Scheduled: {counts['scheduled']} | Running: {counts['running']} | Completed: {counts['completed']} | Failed: {counts['failed']} | Skipped: {counts['skipped']}")


def run_runner(*arguments: str) -> None:
    subprocess.run([sys.executable, "-m", "app.runner", *arguments], cwd=ROOT, check=False)


def toggle_global_pause() -> None:
    state = control_state()
    state["paused"] = not state["paused"]
    save_control(state)
    print("Global engagement paused." if state["paused"] else "Global engagement resumed.")


def toggle_account_pause() -> None:
    account_id = input("Account ID: ").strip()
    if not account_id:
        return
    state = control_state()
    paused = set(state["pausedAccounts"])
    if account_id in paused:
        paused.remove(account_id)
        print(f"Resumed {account_id}.")
    else:
        paused.add(account_id)
        print(f"Paused {account_id}.")
    state["pausedAccounts"] = sorted(paused)
    save_control(state)


def cancel_task() -> None:
    task_id = input("Task ID: ").strip()
    if not task_id:
        return
    try:
        task = update_task(task_id, "cancelled", reason="cancelled_from_cmd")
        print(f"Cancelled {task['taskId']}.")
    except ValueError as error:
        print(error)


def check_config() -> None:
    errors = validate_settings(read_json(SETTINGS_PATH, {}))
    if errors:
        print("Invalid configuration:")
        for error in errors:
            print(f"- {error}")
    else:
        print("Configuration is valid.")


def main() -> int:
    while True:
        status()
        print("\n1 Status  2 View plan  3 Generate plan  4 Run due dry-run  5 Pause/resume all")
        print("6 Pause/resume account  7 Rebuild plan  8 Check config  9 Cancel task  0 Exit")
        choice = input("> ").strip()
        if choice == "1":
            continue
        if choice == "2":
            for task in schedule_data()["tasks"]:
                print(f"{task.get('scheduledAt')}  {task.get('accountId')}  {task.get('status')}  {task.get('taskId')}")
        elif choice == "3":
            run_runner("--generate-plan")
        elif choice == "4":
            run_runner("--run-due")
        elif choice == "5":
            toggle_global_pause()
        elif choice == "6":
            toggle_account_pause()
        elif choice == "7":
            run_runner("--generate-plan", "--replace-plan")
        elif choice == "8":
            check_config()
        elif choice == "9":
            cancel_task()
        elif choice == "0":
            return 0
        else:
            print("Unknown command.")


if __name__ == "__main__":
    raise SystemExit(main())
