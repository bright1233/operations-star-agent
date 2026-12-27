"""Cross-module, per-BitBrowser-profile file locks.

Lock ownership is advisory: a higher-priority job waits longer for an active
session to complete, while engagement jobs never wait and can be rescheduled.
No running browser session is forcibly interrupted.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path


class ProfileBusyError(RuntimeError):
    """Raised when a BitBrowser profile cannot be reserved in time."""


class ProfileLock:
    def __init__(
        self,
        lock_dir: Path,
        profile_id: str,
        module: str,
        timeout_seconds: float = 0,
        stale_minutes: int = 30,
        task_id: str = "",
    ) -> None:
        self.lock_dir = lock_dir
        self.profile_id = str(profile_id)
        self.module = module
        self.timeout_seconds = max(0, timeout_seconds)
        self.stale_minutes = max(1, stale_minutes)
        self.task_id = task_id
        self.path = lock_dir / f"{self.profile_id}.lock"
        self._descriptor: int | None = None

    def acquire(self) -> "ProfileLock":
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout_seconds
        while self._descriptor is None:
            try:
                self._descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                payload = {
                    "profileId": self.profile_id,
                    "module": self.module,
                    "taskId": self.task_id,
                    "pid": os.getpid(),
                    "lockedAt": datetime.now(timezone.utc).isoformat(),
                }
                os.write(self._descriptor, json.dumps(payload).encode("utf-8"))
            except FileExistsError:
                try:
                    age_seconds = time.time() - self.path.stat().st_mtime
                    if age_seconds > self.stale_minutes * 60:
                        self.path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() >= deadline:
                    raise ProfileBusyError(f"Profile {self.profile_id} is busy.")
                time.sleep(0.1)
        return self

    def release(self) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None
            self.path.unlink(missing_ok=True)

    def __enter__(self) -> "ProfileLock":
        return self.acquire()

    def __exit__(self, *_: object) -> None:
        self.release()


def acquire_profile_lock(
    lock_dir: Path,
    profile_id: str,
    module: str,
    timeout_seconds: float,
    stale_minutes: int,
    task_id: str = "",
) -> ProfileLock:
    return ProfileLock(lock_dir, profile_id, module, timeout_seconds, stale_minutes, task_id)
