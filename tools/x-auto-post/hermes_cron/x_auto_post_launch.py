"""Hermes no-agent Cron entry: preflight BitBrowser, then detach one posting pass."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIR / "x_auto_post_cron.config.json"


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def load_config() -> dict:
    if not CONFIG_PATH.is_file():
        raise RuntimeError(f"Cron configuration is missing: {CONFIG_PATH}")
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))


def bitbrowser_health(api_url: str) -> None:
    request = Request(f"{api_url.rstrip('/')}/health", data=b"", method="POST")
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except URLError as error:
        raise RuntimeError(f"BitBrowser main program is unavailable: {error}") from error
    if not payload.get("success"):
        raise RuntimeError(f"BitBrowser health check failed: {payload}")


def process_running(pid_path: Path) -> bool:
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
        if os.name == "nt":
            handle = __import__("ctypes").windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            __import__("ctypes").windll.kernel32.CloseHandle(handle)
            return True
        os.kill(pid, 0)
        return True
    except (OSError, ValueError, FileNotFoundError):
        return False


def main() -> int:
    try:
        config = load_config()
        runtime_dir = Path(config["cronRuntimeDir"])
        pid_path = runtime_dir / "runner.pid"
        status_path = Path(config["cronStatusPath"])
        if process_running(pid_path):
            write_json(status_path, {"ok": True, "action": "already_running", "timestamp": datetime.now().astimezone().isoformat()})
            return 0
        bitbrowser_health(str(config["bitBrowserApiUrl"]))
        runtime_dir.mkdir(parents=True, exist_ok=True)
        command = [str(config["pythonExe"]), "-u", "-m", "app.cron_runner", "--pid-file", str(pid_path), "--cron-status-path", str(status_path)]
        if config.get("live"):
            command.append("--live")
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        output_path = runtime_dir / "runner_output.log"
        error_path = runtime_dir / "runner_error.log"
        with output_path.open("w", encoding="utf-8") as stdout, error_path.open("w", encoding="utf-8") as stderr:
            process = subprocess.Popen(command, cwd=str(config["projectRoot"]), stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, creationflags=flags)
        pid_path.write_text(str(process.pid), encoding="utf-8")
        write_json(status_path, {"ok": True, "action": "started", "pid": process.pid, "live": bool(config.get("live")), "timestamp": datetime.now().astimezone().isoformat(), "stdout": str(output_path), "stderr": str(error_path)})
        return 0
    except Exception as error:
        print(f"x-auto-post Cron failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
