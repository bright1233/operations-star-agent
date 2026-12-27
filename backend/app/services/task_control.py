"""Shared lifecycle controls for queued tasks and their external runners."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil

from app.core.config import settings
from app.models import Task
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)


def task_run_dirs(task_id: str) -> tuple[Path, ...]:
    candidates = (
        Path(settings.web_runtime_root).resolve() / "tasks" / task_id,
        Path(settings.media_root).resolve().parent / "runs" / task_id,
    )
    return tuple(dict.fromkeys(candidates))


def _terminate_pid_file(pid_file: Path, grace_seconds: float = 3.0) -> bool:
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pid_file.unlink(missing_ok=True)
        return False

    try:
        deadline = time.monotonic() + max(0.0, grace_seconds)
        while time.monotonic() < deadline:
            if not psutil.pid_exists(pid):
                return True
            time.sleep(0.25)
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
                check=False,
            )
        else:
            subprocess.run(["kill", "-TERM", str(pid)], capture_output=True, timeout=10, check=False)
        return True
    except (OSError, subprocess.TimeoutExpired):
        logger.warning("Could not terminate task process %s", pid)
        return False
    finally:
        pid_file.unlink(missing_ok=True)


def _write_cancel_signal(run_dir: Path) -> Path | None:
    if not run_dir.is_dir():
        return None
    signal_path = run_dir / "cancel.requested"
    try:
        signal_path.write_text("cancelled by Web task controller", encoding="utf-8")
        return signal_path
    except OSError:
        logger.warning("Could not write task cancellation signal in %s", run_dir)
        return None


def _abandon_external_post(task: Task, run_dir: Path) -> bool:
    if task.type != "x.post.publish":
        return False
    try:
        state = json.loads((run_dir / "post_execution.json").read_text(encoding="utf-8"))
        external_task_id = str(state.get("external_task_id", "")).strip()
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    if not external_task_id:
        return False
    try:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "app.cli",
                "abandon",
                "--task",
                external_task_id,
                "--reason",
                "Cancelled by the Web task controller.",
            ],
            cwd=settings.x_auto_post_root,
            capture_output=True,
            timeout=30,
            check=False,
        )
        return True
    except (OSError, subprocess.TimeoutExpired):
        logger.warning("Could not abandon external post task %s", external_task_id)
        return False


def cancel_task_runtime(task: Task) -> dict[str, Any]:
    """Revoke the queue job and terminate any task-scoped external runners."""
    result: dict[str, Any] = {
        "celery_revoked": False,
        "processes_terminated": 0,
        "external_task_abandoned": False,
    }
    celery_task_id = str((task.params or {}).get("celery_task_id", "")).strip()
    if celery_task_id:
        try:
            # Do not terminate the shared solo worker; kill only task-scoped child processes below.
            celery_app.control.revoke(celery_task_id, terminate=False)
            result["celery_revoked"] = True
        except Exception:
            logger.exception("Could not revoke Celery task %s", celery_task_id)

    run_dirs = task_run_dirs(task.id)
    for run_dir in run_dirs:
        signal_path = _write_cancel_signal(run_dir)
        try:
            for pid_file in (
                run_dir / "reply_process.pid",
                run_dir / "supervisor.pid",
                run_dir / "post_process.pid",
                run_dir / "engagement_process.pid",
            ):
                if pid_file.exists() and _terminate_pid_file(pid_file):
                    result["processes_terminated"] += 1
            if task.type == "x.post.publish" and _abandon_external_post(task, run_dir):
                result["external_task_abandoned"] = True
        finally:
            if signal_path is not None:
                signal_path.unlink(missing_ok=True)
    return result
