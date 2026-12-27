import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def cdp_is_alive(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=3) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def resolve_edge_profile_dir(user_data_dir: Path, profile_name: str) -> str:
    local_state_path = user_data_dir / "Local State"
    try:
        local_state = json.loads(local_state_path.read_text(encoding="utf-8-sig"))
        info_cache = local_state.get("profile", {}).get("info_cache", {})
        for profile_dir, profile_info in info_cache.items():
            if str(profile_info.get("name", "")).casefold() == str(profile_name).casefold():
                return profile_dir
    except Exception:
        pass
    return profile_name


def ensure_edge_cdp(skill_dir: Path) -> dict:
    config = read_json(skill_dir / "config.json")
    port = int(config.get("edgeDebugPort", 9224))
    if cdp_is_alive(port):
        return {"ok": True, "action": "already_alive", "port": port}

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    user_data_dir = Path(config.get(
        "edgeUserDataDir",
        os.environ.get(
            "HERMES_EDGE_USER_DATA_DIR",
            str(Path(local_app_data) / "Microsoft" / "Edge" / "User Data"),
        ),
    ))
    profile_name = config.get("edgeProfileName", os.environ.get("HERMES_EDGE_PROFILE_NAME", "main"))
    profile_dir = resolve_edge_profile_dir(user_data_dir, profile_name)

    edge_exe = os.environ.get("HERMES_EDGE_EXE") or "msedge.exe"
    command = [
        edge_exe,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        f"--profile-directory={profile_dir}",
        "https://x.com/home",
    ]
    subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    for _ in range(30):
        if cdp_is_alive(port):
            return {
                "ok": True,
                "action": "started",
                "port": port,
                "userDataDir": str(user_data_dir),
                "profileDirectory": profile_dir,
            }
        time.sleep(1)

    return {
        "ok": False,
        "action": "start_attempted_but_cdp_unavailable",
        "port": port,
        "userDataDir": str(user_data_dir),
        "profileDirectory": profile_dir,
        "hint": "If Edge was already running without remote debugging, close Edge and rerun, or start Edge manually with --remote-debugging-port=9224.",
    }


def main() -> int:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        print("LOCALAPPDATA is not set; cannot locate Hermes home.", file=sys.stderr)
        return 2

    skill_dir = Path(local_app_data) / "hermes" / "skills" / "x-auto-reply-hermes"
    scripts_dir = skill_dir / "scripts"
    launcher = scripts_dir / "launch_auto_reply_runner.ps1"
    status_path = scripts_dir / "launcher_status.json"
    pid_path = scripts_dir / "runner.pid"
    stdout_path = scripts_dir / "runner_output.log"
    stderr_path = scripts_dir / "runner_error.log"

    if not launcher.exists():
        print(f"Launcher not found: {launcher}", file=sys.stderr)
        return 2

    edge_status = ensure_edge_cdp(skill_dir)
    if not edge_status.get("ok"):
        print(json.dumps({"edge": edge_status}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 3

    command = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(launcher),
        "-WindowStart",
        "02:00",
        "-WindowEnd",
        "12:00",
    ]

    result = subprocess.run(
        command,
        cwd=str(scripts_dir),
        text=True,
        capture_output=True,
        timeout=120,
    )

    if result.stdout.strip():
        print(result.stdout.strip())
    if result.stderr.strip():
        print(result.stderr.strip(), file=sys.stderr)

    summary = {
        "edge": edge_status,
        "launcher": str(launcher),
        "status": str(status_path),
        "pidFile": str(pid_path),
        "stdout": str(stdout_path),
        "stderr": str(stderr_path),
    }
    if status_path.exists():
        try:
            summary["launcherStatus"] = json.loads(status_path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            summary["launcherStatusReadError"] = str(exc)
    if pid_path.exists():
        summary["pid"] = pid_path.read_text(encoding="utf-8-sig").strip()

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
