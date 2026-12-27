"""Hermes no-agent Cron entry point for the BitBrowser multi-account runner."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIR / "x_multi_account_reply_nightly.config.json"


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def load_config() -> dict:
    if not CONFIG_PATH.is_file():
        raise RuntimeError(f"Cron configuration is missing: {CONFIG_PATH}")
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))


def bitbrowser_profiles(api_url: str) -> list[dict]:
    request = Request(
        f"{api_url.rstrip('/')}/browser/list",
        data=json.dumps({"page": 0, "pageSize": 100}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except URLError as error:
        raise RuntimeError(f"BitBrowser API unavailable: {error}") from error
    if not payload.get("success"):
        raise RuntimeError(f"BitBrowser API returned an error: {payload.get('msg')}")
    return list((payload.get("data") or {}).get("list") or [])


def bitbrowser_health(api_url: str) -> None:
    request = Request(f"{api_url.rstrip('/')}/health", data=b"", method="POST")
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except URLError as error:
        raise RuntimeError(f"BitBrowser main program is unavailable: {error}") from error
    if not payload.get("success"):
        raise RuntimeError(f"BitBrowser health check failed: {payload.get('msg', payload)}")


def preflight(config: dict) -> dict:
    registry_path = Path(config["accountsPath"])
    registry = json.loads(registry_path.read_text(encoding="utf-8-sig"))
    expected_ids = {str(account["profileId"]) for account in registry.get("accounts", [])}
    if not expected_ids:
        raise RuntimeError("accounts.json does not contain any profiles")

    api_url = str(config["bitBrowserApiUrl"])
    bitbrowser_health(api_url)
    profiles = bitbrowser_profiles(api_url)
    available_ids = {str(profile.get("id", "")) for profile in profiles}
    missing = sorted(expected_ids - available_ids)
    if missing:
        raise RuntimeError(f"BitBrowser profiles are missing: {', '.join(missing)}")
    return {"accountCount": len(expected_ids), "profileCount": len(profiles)}


def start_launcher(config: dict, status_path: Path) -> int:
    """Start the supervisor directly so Hermes has no PowerShell child to reap."""
    runtime_dir = Path(config["cronRuntimeDir"])
    runtime_dir.mkdir(parents=True, exist_ok=True)
    pid_path = runtime_dir / "launcher.pid"
    output_path = runtime_dir / "launcher_output.log"
    error_path = runtime_dir / "launcher_error.log"

    command = [
        str(config["pythonExe"]), "-u", str(config["multiAccountLauncherPath"]),
        "--accounts", str(config["accountsPath"]),
        "--base-config", str(config["baseConfigPath"]),
        "--runner", str(config["runnerPath"]),
        "--window-start", str(config["windowStart"]),
        "--window-end", str(config["windowEnd"]),
        "--supervisor-pid-file", str(pid_path),
    ]
    if config.get("live"):
        command.append("--live")

    creation_flags = 0
    if os.name == "nt":
        creation_flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )

    with output_path.open("w", encoding="utf-8") as stdout, error_path.open("w", encoding="utf-8") as stderr:
        process = subprocess.Popen(
            command,
            cwd=str(config["projectRoot"]),
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            creationflags=creation_flags,
        )
    pid_path.write_text(str(process.pid), encoding="utf-8")
    write_json(status_path, {
        "ok": True,
        "stage": "launcher_started",
        "pid": process.pid,
        "windowStart": config["windowStart"],
        "windowEnd": config["windowEnd"],
        "stdout": str(output_path),
        "stderr": str(error_path),
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
    })
    return process.pid


def main() -> int:
    try:
        config = load_config()
        status_path = Path(config["cronStatusPath"])
        retry_count = int(config.get("preflightRetries", 3))
        retry_wait = int(config.get("preflightRetryWaitSeconds", 300))
        last_error = ""
        for attempt in range(1, retry_count + 1):
            try:
                result = preflight(config)
                break
            except Exception as error:
                last_error = str(error)
                if attempt < retry_count:
                    time.sleep(retry_wait)
        else:
            write_json(status_path, {
                "ok": False,
                "stage": "bitbrowser_preflight",
                "attempts": retry_count,
                "error": last_error,
                "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
            })
            print(f"Multi-account Cron preflight failed: {last_error}", file=sys.stderr)
            return 3

        launcher_pid = start_launcher(config, status_path)
        summary = {
            "ok": True,
            "stage": "launcher_started",
            "preflight": result,
            "launcherPid": launcher_pid,
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        write_json(status_path, summary)
        print(f"Started multi-account launcher as PID {launcher_pid}")
        return 0
    except Exception as error:
        print(f"Multi-account Cron failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
