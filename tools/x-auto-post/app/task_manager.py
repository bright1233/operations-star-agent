from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.json_store import exclusive_lock, read_json, write_json


ACTIVE_STATUSES = {"browser_starting", "composing", "uploading", "publishing"}
TERMINAL_STATUSES = {"published", "failed", "cancelled", "needs_review", "dry_run_complete"}
DUE_STATUSES = {"scheduled", "retry_scheduled"}


class TaskManager:
    def __init__(self, runtime_dir: Path) -> None:
        self.runtime_dir = runtime_dir
        self.tasks_path = runtime_dir / "tasks.json"
        self.usage_path = runtime_dir / "material_usage.json"
        self.posts_path = runtime_dir / "posts.json"
        self.alerts_path = runtime_dir / "alerts.json"
        self.lock_path = runtime_dir / "state.lock"

    def tasks(self) -> list[dict[str, Any]]:
        return read_json(self.tasks_path, [])

    def task(self, task_id: str) -> dict[str, Any] | None:
        return next((item for item in self.tasks() if item.get("taskId") == task_id), None)

    def create(self, role_id: str, material: dict[str, Any], text: str, scheduled_at: datetime, request_id: str = "", window_key: str = "", max_attempts: int = 2) -> dict[str, Any]:
        with exclusive_lock(self.lock_path):
            tasks = self.tasks()
            if window_key:
                existing = next((item for item in tasks if item.get("windowKey") == window_key), None)
                if existing:
                    return existing
            if request_id:
                existing = next((item for item in tasks if item.get("requestId") == request_id), None)
                if existing:
                    return existing
            now = datetime.now(timezone.utc).isoformat()
            task = {
                "schemaVersion": 2,
                "taskId": uuid.uuid4().hex,
                "requestId": request_id,
                "windowKey": window_key,
                "roleId": str(role_id),
                "material": material,
                "text": text,
                "scheduledAt": scheduled_at.astimezone(timezone.utc).isoformat(),
                "nextAttemptAt": scheduled_at.astimezone(timezone.utc).isoformat(),
                "status": "scheduled",
                "attemptCount": 0,
                "retryCount": 0,
                "maxAttempts": max(1, int(max_attempts)),
                "failureStage": "",
                "publishEvidence": {},
                "createdAt": now,
                "updatedAt": now,
                "error": "",
            }
            tasks.append(task)
            write_json(self.tasks_path, tasks)
            return task

    def update(self, task_id: str, status: str, **changes: Any) -> dict[str, Any]:
        with exclusive_lock(self.lock_path):
            tasks = self.tasks()
            for task in tasks:
                if task.get("taskId") == task_id:
                    task.update(changes)
                    task["status"] = status
                    if status in {"published", "dry_run_complete"} and "error" not in changes:
                        task["error"] = ""
                    task["updatedAt"] = datetime.now(timezone.utc).isoformat()
                    write_json(self.tasks_path, tasks)
                    return task
            raise ValueError(f"unknown taskId: {task_id}")

    def due_tasks(self, now: datetime) -> list[dict[str, Any]]:
        due: list[dict[str, Any]] = []
        for task in self.tasks():
            if task.get("status") not in DUE_STATUSES:
                continue
            raw = str(task.get("nextAttemptAt") or task.get("scheduledAt") or "")
            try:
                if datetime.fromisoformat(raw).astimezone(timezone.utc) <= now:
                    due.append(task)
            except ValueError:
                continue
        return sorted(due, key=lambda item: str(item.get("nextAttemptAt") or item.get("scheduledAt")))

    def claim_for_execution(self, task_id: str) -> dict[str, Any]:
        """Claim a due task while keeping one browser session per role."""
        with exclusive_lock(self.lock_path):
            tasks = self.tasks()
            task = next((item for item in tasks if item.get("taskId") == task_id), None)
            if not task:
                raise ValueError(f"unknown taskId: {task_id}")
            if task.get("status") not in DUE_STATUSES:
                raise ValueError(f"task {task_id} cannot be claimed from {task.get('status')}")
            if any(item.get("roleId") == task["roleId"] and item.get("taskId") != task_id and item.get("status") in ACTIVE_STATUSES for item in tasks):
                raise RuntimeError(f"role {task['roleId']} already has an active browser task")
            task["attemptCount"] = int(task.get("attemptCount", task.get("retryCount", 0))) + 1
            task["retryCount"] = max(0, task["attemptCount"] - 1)
            task["lastAttemptAt"] = datetime.now(timezone.utc).isoformat()
            task["executionId"] = uuid.uuid4().hex
            task["status"] = "browser_starting"
            task["updatedAt"] = datetime.now(timezone.utc).isoformat()
            write_json(self.tasks_path, tasks)
            return task

    def schedule_retry(self, task_id: str, stage: str, error: str, delay_minutes: int = 5) -> dict[str, Any]:
        task = self.task(task_id)
        if not task:
            raise ValueError(f"unknown taskId: {task_id}")
        attempts = int(task.get("attemptCount", 0))
        maximum = int(task.get("maxAttempts", 2))
        if attempts >= maximum:
            result = self.update(task_id, "failed", failureStage=stage, error=error)
            self.add_alert("error", "task_failed", result, error)
            return result
        next_attempt = datetime.now(timezone.utc) + timedelta(minutes=max(1, delay_minutes))
        return self.update(task_id, "retry_scheduled", failureStage=stage, error=error, nextAttemptAt=next_attempt.isoformat())

    def cancel(self, task_id: str, reason: str = "Cancelled by operator.") -> dict[str, Any]:
        task = self.task(task_id)
        if not task:
            raise ValueError(f"unknown taskId: {task_id}")
        if task.get("status") in ACTIVE_STATUSES | {"published", "dry_run_complete"}:
            raise ValueError(f"task {task_id} cannot be cancelled from {task.get('status')}")
        return self.update(task_id, "cancelled", error=reason)

    def manual_retry(self, task_id: str) -> dict[str, Any]:
        task = self.task(task_id)
        if not task or task.get("status") not in {"failed", "needs_review"}:
            raise ValueError(f"task {task_id} is not available for manual retry")
        return self.update(task_id, "scheduled", error="", failureStage="", nextAttemptAt=datetime.now(timezone.utc).isoformat())

    def confirm_manual_publish(self, task_id: str, note: str = "Manually verified on X.") -> dict[str, Any]:
        task = self.task(task_id)
        if not task or task.get("status") != "needs_review":
            raise ValueError(f"task {task_id} is not awaiting manual review")
        self.record_publish(task, str(task.get("postUrl", "")), "manual_verification")
        return self.update(
            task_id,
            "published",
            error="",
            confirmation="manual_verification",
            publishEvidence={**dict(task.get("publishEvidence") or {}), "manualVerification": note, "verifiedAt": datetime.now(timezone.utc).isoformat()},
        )

    def recover_stale_active_tasks(self, now: datetime, timeout_minutes: int) -> list[dict[str, Any]]:
        recovered: list[dict[str, Any]] = []
        for task in self.tasks():
            if task.get("status") not in ACTIVE_STATUSES:
                continue
            try:
                updated = datetime.fromisoformat(str(task.get("updatedAt", ""))).astimezone(timezone.utc)
            except ValueError:
                continue
            if updated + timedelta(minutes=timeout_minutes) > now:
                continue
            if task.get("status") == "publishing":
                result = self.update(task["taskId"], "needs_review", failureStage="post_publish_verify", error="Execution timed out after the publish stage; verify X before retrying.")
                self.add_alert("warning", "needs_review", result, result["error"])
            else:
                result = self.schedule_retry(task["taskId"], "execution_timeout", "Execution timed out before publish.")
            recovered.append(result)
        return recovered

    def add_alert(self, severity: str, kind: str, task: dict[str, Any], message: str) -> None:
        with exclusive_lock(self.lock_path):
            alerts = read_json(self.alerts_path, [])
            alerts.append({"alertId": uuid.uuid4().hex, "severity": severity, "kind": kind, "taskId": task.get("taskId", ""), "roleId": task.get("roleId", ""), "message": message, "createdAt": datetime.now(timezone.utc).isoformat(), "resolvedAt": ""})
            write_json(self.alerts_path, alerts[-200:])

    def used_ids(self, role_id: str) -> set[str]:
        records = read_json(self.usage_path, [])
        return {str(item.get("materialId")) for item in records if str(item.get("roleId")) == str(role_id)}

    def published_texts(self, role_id: str, limit: int = 50) -> list[str]:
        texts = [str(task.get("text", "")) for task in self.tasks() if str(task.get("roleId")) == str(role_id) and task.get("status") == "published"]
        return [text for text in texts if text][-limit:]

    def record_publish(self, task: dict[str, Any], post_url: str, confirmation: str) -> None:
        with exclusive_lock(self.lock_path):
            usage = read_json(self.usage_path, [])
            if not any(item.get("taskId") == task["taskId"] for item in usage):
                usage.append({"roleId": task["roleId"], "materialId": task["material"]["materialId"], "taskId": task["taskId"], "usedAt": datetime.now(timezone.utc).isoformat()})
                write_json(self.usage_path, usage)
            posts = read_json(self.posts_path, [])
            if not any(item.get("taskId") == task["taskId"] for item in posts):
                posts.append({"taskId": task["taskId"], "roleId": task["roleId"], "url": post_url, "confirmation": confirmation, "publishedAt": datetime.now(timezone.utc).isoformat()})
                write_json(self.posts_path, posts)
