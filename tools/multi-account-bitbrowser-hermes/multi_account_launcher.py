"""Run isolated Hermes jobs for BitBrowser profiles.

The launcher stores only stable BitBrowser profile IDs. It opens each profile
through BitBrowser's local API at run time, receives the current CDP endpoint,
and starts one runner process per selected account.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen


MODULE_DIR = Path(__file__).resolve().parent
WORKSPACE_ROOT = MODULE_DIR.parent
sys.path.insert(0, str(WORKSPACE_ROOT))
from shared.profile_lock import ProfileBusyError, ProfileLock

TASK_REGISTRY = Path(os.environ.get("HERMES_TASK_REGISTRY", str(MODULE_DIR / "runtime" / "unified_tasks.json"))).expanduser()
TASK_EVENT_ROOT = Path(os.environ.get("HERMES_TASK_EVENT_ROOT", str(MODULE_DIR / "runtime" / "tasks"))).expanduser()


def enabled_reply_tasks() -> dict[str, dict[str, Any]] | None:
    if not TASK_REGISTRY.is_file():
        return None
    payload = load_json(TASK_REGISTRY)
    tasks = payload.get("tasks", [])
    if not isinstance(tasks, list):
        raise ValueError("unified tasks.json: tasks must be an array")
    return {
        str(item["accountId"]): item
        for item in tasks
        if item.get("type") == "reply" and item.get("enabled") is True and item.get("accountId")
    }


def apply_reply_task(account: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    """Overlay a unified reply task's independent schedule at launch time."""
    result = dict(account)
    schedule = task.get("schedule") or {}
    if not isinstance(schedule, dict):
        raise ValueError(f"schedule for task {task.get('taskId')} must be an object")
    result["schedule"] = {
        "windowStart": schedule.get("windowStart", (account.get("schedule") or {}).get("windowStart")),
        "windowEnd": schedule.get("windowEnd", (account.get("schedule") or {}).get("windowEnd")),
        "replyIntervalMinSeconds": schedule.get("intervalMinSeconds", (account.get("schedule") or {}).get("replyIntervalMinSeconds")),
        "replyIntervalMaxSeconds": schedule.get("intervalMaxSeconds", (account.get("schedule") or {}).get("replyIntervalMaxSeconds")),
    }
    if schedule.get("dailyLimit") is not None:
        result["dailyLimit"] = int(schedule["dailyLimit"])
    result["_unifiedTaskId"] = str(task["taskId"])
    return result


def append_task_event(task_id: str, event: str, message: str, **details: Any) -> None:
    event_path = TASK_EVENT_ROOT / task_id / "events.jsonl"
    event_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"ts": datetime.now().astimezone().isoformat(), "event": event, "message": message, **details}
    with event_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
RUNTIME_DIR = Path(os.environ.get("HERMES_RUNTIME_ROOT", str(MODULE_DIR / "runtime"))).expanduser()


def load_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8-sig") as handle:
        return json.load(handle)


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)


def parse_clock(value: str) -> tuple[int, int]:
    try:
        hour, minute = (int(part) for part in value.split(":"))
    except ValueError as error:
        raise argparse.ArgumentTypeError("time must use HH:MM") from error
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise argparse.ArgumentTypeError("time must use HH:MM")
    return hour, minute


def window_bounds(start: str, end: str) -> tuple[datetime, datetime]:
    start_hour, start_minute = parse_clock(start)
    end_hour, end_minute = parse_clock(end)
    today = datetime.now().date()
    starts = datetime.combine(today, datetime.min.time()).replace(
        hour=start_hour, minute=start_minute
    )
    ends = datetime.combine(today, datetime.min.time()).replace(
        hour=end_hour, minute=end_minute
    )
    if ends <= starts:
        ends += timedelta(days=1)
    return starts, ends


def bitbrowser_health(api_url: str) -> None:
    """Confirm that the local BitBrowser service is running before opening profiles."""
    request = Request(f"{api_url.rstrip('/')}/health", data=b"", method="POST")
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except URLError as error:
        raise RuntimeError(f"BitBrowser main program is unavailable: {error}") from error
    if not payload.get("success"):
        raise RuntimeError(f"BitBrowser health check failed: {payload.get('msg', payload)}")


def wait_for_cdp(cdp_url: str, timeout_seconds: int = 60) -> None:
    """Wait until the profile's CDP endpoint accepts connections."""
    deadline = time.monotonic() + timeout_seconds
    last_error = ""
    while time.monotonic() < deadline:
        try:
            with urlopen(f"{cdp_url.rstrip('/')}/json/version", timeout=5) as response:
                payload = json.load(response)
            if payload.get("webSocketDebuggerUrl"):
                return
            last_error = f"unexpected CDP response: {payload}"
        except (URLError, ValueError, json.JSONDecodeError) as error:
            last_error = str(error)
        time.sleep(2)
    raise RuntimeError(f"CDP endpoint did not become ready for {cdp_url}: {last_error}")


def bitbrowser_open(api_url: str, profile_id: str, attempts: int = 3) -> str:
    """Open a profile, allowing BitBrowser time to recover from API throttling."""
    last_error = ""
    for attempt in range(1, attempts + 1):
        body = json.dumps({"id": profile_id, "queue": True}).encode("utf-8")
        request = Request(
            f"{api_url.rstrip('/')}/browser/open",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=60) as response:
                payload = json.load(response)
        except URLError as error:
            last_error = f"BitBrowser API unavailable: {error}"
        else:
            address = str((payload.get("data") or {}).get("http") or "").strip()
            if payload.get("success") and address:
                cdp_url = f"http://{address.lstrip('/')}"
                try:
                    wait_for_cdp(cdp_url)
                    return cdp_url
                except RuntimeError as error:
                    last_error = str(error)
            else:
                last_error = f"BitBrowser did not return CDP for {profile_id}: {payload}"

        if attempt < attempts:
            wait_seconds = attempt * 5
            print(f"BitBrowser open attempt {attempt}/{attempts} failed for {profile_id}; retrying in {wait_seconds}s")
            time.sleep(wait_seconds)

    raise RuntimeError(last_error)


def process_is_running(pid_path: Path) -> bool:
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
        if os.name == "nt":
            # os.kill(pid, 0) can raise SystemError on some Windows Python
            # builds. Querying the process handle avoids that runtime bug.
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        os.kill(pid, 0)
        return True
    except (FileNotFoundError, ProcessLookupError, ValueError, PermissionError, OSError, SystemError):
        return False


def selected_accounts(registry: dict[str, Any], requested: list[str]) -> list[dict[str, Any]]:
    accounts = registry.get("accounts") or []
    by_id = {account.get("accountId"): account for account in accounts}
    if not requested:
        return accounts
    missing = [account_id for account_id in requested if account_id not in by_id]
    if missing:
        raise ValueError(f"unknown accountId: {', '.join(missing)}")
    return [by_id[account_id] for account_id in requested]


def account_window(account: dict[str, Any], default_start: str, default_end: str) -> tuple[str, str, datetime, datetime]:
    schedule = account.get("schedule") or {}
    if not isinstance(schedule, dict):
        raise ValueError(f"schedule for {account['accountId']} must be an object")
    start = str(schedule.get("windowStart") or default_start)
    end = str(schedule.get("windowEnd") or default_end)
    starts, ends = window_bounds(start, end)
    return start, end, starts, ends


def build_account_config(
    base_config: dict[str, Any], account: dict[str, Any], api_url: str, account_dir: Path
) -> dict[str, Any]:
    config = dict(base_config)
    account_id = str(account["accountId"])
    overrides = account.get("overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError(f"overrides for {account_id} must be an object")
    config.update(overrides)
    schedule = account.get("schedule") or {}
    for key in ("replyIntervalMinSeconds", "replyIntervalMaxSeconds"):
        if key in schedule:
            config[key] = int(schedule[key])
    config.update(
        {
            "accountId": account_id,
            "browserProvider": "bitbrowser",
            "bitBrowserApiUrl": api_url,
            "bitBrowserProfileId": str(account["profileId"]),
            "stateDir": str(account_dir / "state"),
            "dailyLimit": int(account.get("dailyLimit", base_config.get("dailyLimit", 1))),
        }
    )
    return config


def start_runner(
    python_exe: str,
    runner_path: Path,
    config_path: Path,
    account_dir: Path,
    start: str,
    end: str,
    dry_run: bool,
    force: bool,
) -> subprocess.Popen[bytes]:
    pid_path = account_dir / "runner.pid"
    if process_is_running(pid_path):
        if not force:
            raise RuntimeError(f"{config_path.stem} already has a running task")
        print(f"clearing existing runner PID for {config_path.stem} because --force was supplied")

    environment = os.environ.copy()
    environment["HERMES_CONFIG_PATH"] = str(config_path)
    command = [python_exe, "-u", str(runner_path), "--window-start", start, "--window-end", end]
    if dry_run:
        command.append("--dry-run")

    stdout = (account_dir / "runner_output.log").open("w", encoding="utf-8")
    stderr = (account_dir / "runner_error.log").open("w", encoding="utf-8")
    process = subprocess.Popen(
        command,
        cwd=str(runner_path.parent),
        env=environment,
        stdout=stdout,
        stderr=stderr,
    )
    pid_path.write_text(str(process.pid), encoding="utf-8")
    return process


def stop_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch isolated BitBrowser Hermes account jobs")
    parser.add_argument("--accounts", type=Path, default=MODULE_DIR / "accounts.json")
    parser.add_argument("--base-config", type=Path, required=True)
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--account", action="append", default=[], help="accountId; repeat as needed")
    parser.add_argument("--window-start", required=True, help="HH:MM")
    parser.add_argument("--window-end", required=True, help="HH:MM")
    parser.add_argument("--live", action="store_true", help="publish replies; default is dry-run")
    parser.add_argument("--force", action="store_true", help="ignore existing runner PID files")
    parser.add_argument("--run-now", action="store_true", help="start selected accounts immediately for a controlled test")
    parser.add_argument(
        "--supervisor-pid-file",
        type=Path,
        help="PID marker to remove when this supervisor exits",
    )
    args = parser.parse_args()

    # Resolve before changing a child process's working directory. This keeps
    # relative CLI paths valid when the runner is launched from its own folder.
    args.accounts = args.accounts.resolve()
    args.base_config = args.base_config.resolve()
    args.runner = args.runner.resolve()

    if not args.base_config.is_file() or not args.runner.is_file():
        parser.error("--base-config and --runner must point to existing files")

    try:
        registry = load_json(args.accounts)
        base_config = load_json(args.base_config)
        accounts = selected_accounts(registry, args.account)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))

    task_overrides = enabled_reply_tasks()
    scheduled_accounts: list[tuple[dict[str, Any], str, str, datetime, datetime]] = []
    for account in accounts:
        account_id = str(account.get("accountId"))
        unified_task = task_overrides.get(account_id) if task_overrides is not None else None
        # A task-level enable is authoritative in the unified console. This
        # keeps legacy account-level pauses from blocking an explicitly started task.
        if account.get("enabled", True) is False and unified_task is None:
            continue
        if task_overrides is not None and unified_task is None:
            continue
        if task_overrides is not None:
            account = apply_reply_task(account, unified_task)
        try:
            start, end, starts, ends = account_window(account, args.window_start, args.window_end)
        except ValueError as error:
            parser.error(str(error))
        if args.run_now:
            starts = datetime.now()
            ends = starts + timedelta(minutes=15)
        if datetime.now() < ends:
            scheduled_accounts.append((account, start, end, starts, ends))
    if not scheduled_accounts:
        parser.error("no enabled accounts have an active or upcoming reply window")
    scheduled_accounts.sort(key=lambda item: item[3])

    api_url = str(registry.get("bitBrowserApiUrl", "http://127.0.0.1:54345"))
    processes: list[tuple[subprocess.Popen[bytes], Path, ProfileLock]] = []
    failures: list[str] = []
    try:
        bitbrowser_health(api_url)
        print("BitBrowser main program is ready")
        for account, account_start, account_end, starts, ends in scheduled_accounts:
            if datetime.now() < starts:
                time.sleep((starts - datetime.now()).total_seconds())
            if datetime.now() >= ends:
                continue
            # The GUI can pause one account after this supervisor has started.
            # Reload the registry immediately before launch so a waiting
            # supervisor does not start an account that was subsequently paused.
            refreshed_registry = load_json(args.accounts)
            refreshed = next(
                (item for item in refreshed_registry.get("accounts", []) if item.get("accountId") == account.get("accountId")),
                None,
            )
            refreshed_tasks = enabled_reply_tasks()
            account_id = str(account["accountId"])
            if not refreshed or (
                refreshed.get("enabled", True) is False
                and (refreshed_tasks is None or account_id not in refreshed_tasks)
            ):
                print(f"skipped disabled account {account_id}")
                continue
            if refreshed_tasks is not None:
                if account_id not in refreshed_tasks:
                    print(f"skipped paused task {account_id}")
                    continue
                account = apply_reply_task(refreshed, refreshed_tasks[account_id])
            else:
                account = refreshed
            account_id = str(account["accountId"])
            account_dir = RUNTIME_DIR / account_id
            account_dir.mkdir(parents=True, exist_ok=True)
            lock = ProfileLock(
                Path(os.environ.get("HERMES_PROFILE_LOCK_ROOT", str(WORKSPACE_ROOT / "runtime" / "profile-locks"))).expanduser(),
                str(account["profileId"]),
                "reply",
                timeout_seconds=5,
                stale_minutes=30,
                task_id=account_id,
            )
            try:
                lock.acquire()
                cdp_url = bitbrowser_open(api_url, str(account["profileId"]))
                write_json(
                    account_dir / "cdp.json",
                    {
                        "accountId": account_id,
                        "profileId": account["profileId"],
                        "cdpUrl": cdp_url,
                        "observedAt": datetime.now().isoformat(timespec="seconds"),
                    },
                )
                config_path = account_dir / "config.json"
                write_json(config_path, build_account_config(base_config, account, api_url, account_dir))
                process = start_runner(
                    args.python,
                    args.runner,
                    config_path,
                    account_dir,
                    account_start,
                    account_end,
                    dry_run=not args.live,
                    force=args.force,
                )
                processes.append((process, account_dir / "runner.pid", lock))
                if account.get("_unifiedTaskId"):
                    append_task_event(str(account["_unifiedTaskId"]), "runner_started", "回复 Runner 已启动", pid=process.pid)
                print(f"started {account_id}: {cdp_url}")
            except Exception as error:
                lock.release()
                if account.get("_unifiedTaskId"):
                    append_task_event(str(account["_unifiedTaskId"]), "runner_start_failed", "回复 Runner 启动失败", error=str(error))
                failures.append(f"{account_id}: {error}")
                print(f"failed {account_id}: {error}", file=sys.stderr)

        if not processes:
            raise RuntimeError("no account runners started: " + "; ".join(failures))

        final_end = max(item[4] for item in scheduled_accounts)
        while datetime.now() < final_end and any(process.poll() is None for process, _, _ in processes):
            time.sleep(1)
    except KeyboardInterrupt:
        print("stopping account tasks")
    finally:
        # The upstream runner sleeps between replies. Enforce the requested end
        # time here so a child cannot publish after this supervisor exits.
        for process, pid_path, lock in processes:
            return_code = process.poll()
            if return_code not in (None, 0):
                error_log = pid_path.parent / "runner_error.log"
                try:
                    error_text = error_log.read_text(encoding="utf-8")[-2000:].strip()
                except OSError:
                    error_text = ""
                task_id = next(
                    (item[0].get("_unifiedTaskId") for item in scheduled_accounts if str(item[0].get("accountId")) == pid_path.parent.name),
                    None,
                )
                if task_id:
                    append_task_event(
                        str(task_id),
                        "runner_exited_failed",
                        "回复 Runner 异常退出",
                        returnCode=return_code,
                        error=error_text or "runner_error.log 未提供错误文本",
                    )
            stop_process(process)
            pid_path.unlink(missing_ok=True)
            lock.release()
            task_id = next((item[0].get("_unifiedTaskId") for item in scheduled_accounts if str(item[0].get("accountId")) == pid_path.parent.name), None)
            if task_id:
                append_task_event(str(task_id), "runner_stopped", "回复 Runner 监督器已结束")
        if args.supervisor_pid_file:
            args.supervisor_pid_file.unlink(missing_ok=True)

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
