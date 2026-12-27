"""Persistent engagement session planning and local runtime controls."""

from __future__ import annotations

import random
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.json_store import read_json, write_json


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.environ.get("X_AGENT_OPS_RUNTIME_ROOT", str(ROOT / "runtime"))).expanduser()
CONTROL_PATH = RUNTIME / "control.json"
SCHEDULE_PATH = RUNTIME / "schedule.json"


def validate_settings(settings: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    numeric_pairs = (
        ("sessionsPerDayMin", "sessionsPerDayMax"),
        ("sessionDurationMinSeconds", "sessionDurationMaxSeconds"),
        ("scrollsPerSessionMin", "scrollsPerSessionMax"),
        ("dwellMinSeconds", "dwellMaxSeconds"),
    )
    for minimum, maximum in numeric_pairs:
        try:
            if float(settings[minimum]) < 0 or float(settings[minimum]) > float(settings[maximum]):
                errors.append(f"{minimum} must be non-negative and no greater than {maximum}")
        except (KeyError, TypeError, ValueError):
            errors.append(f"{minimum} and {maximum} must be numbers")
    try:
        if not 0 <= float(settings["likeProbability"]) <= 1:
            errors.append("likeProbability must be between 0 and 1")
    except (KeyError, TypeError, ValueError):
        errors.append("likeProbability must be a number between 0 and 1")
    for key in ("dailyLikeLimit", "maxLikesPerSession"):
        try:
            if int(settings[key]) < 0:
                errors.append(f"{key} must be non-negative")
        except (KeyError, TypeError, ValueError):
            errors.append(f"{key} must be a non-negative integer")
    for key in ("sessionWindowStart", "sessionWindowEnd"):
        try:
            hour, minute = (int(part) for part in str(settings[key]).split(":"))
            if not 0 <= hour <= 23 or not 0 <= minute <= 59:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            errors.append(f"{key} must use HH:MM")
    return errors


def control_state() -> dict[str, Any]:
    state = read_json(CONTROL_PATH, {})
    state.setdefault("paused", False)
    state.setdefault("pausedAccounts", [])
    return state


def save_control(state: dict[str, Any]) -> None:
    state["updatedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
    state["pausedAccounts"] = sorted(set(str(value) for value in state.get("pausedAccounts", [])))
    write_json(CONTROL_PATH, state)


def account_is_paused(account_id: str) -> bool:
    state = control_state()
    return bool(state["paused"] or account_id in state["pausedAccounts"])


def schedule_data() -> dict[str, Any]:
    payload = read_json(SCHEDULE_PATH, {})
    payload.setdefault("date", datetime.now().date().isoformat())
    payload.setdefault("tasks", [])
    return payload


def save_schedule(payload: dict[str, Any]) -> None:
    payload["updatedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
    write_json(SCHEDULE_PATH, payload)


def _bounds(day: date, start: str, end: str) -> tuple[datetime, datetime]:
    start_hour, start_minute = (int(part) for part in start.split(":"))
    end_hour, end_minute = (int(part) for part in end.split(":"))
    begins = datetime.combine(day, datetime.min.time()).replace(hour=start_hour, minute=start_minute)
    finishes = datetime.combine(day, datetime.min.time()).replace(hour=end_hour, minute=end_minute)
    if finishes <= begins:
        finishes += timedelta(days=1)
    return begins, finishes


def generate_daily_plan(accounts: list[dict[str, Any]], settings: dict[str, Any], target_day: date | None = None) -> dict[str, Any]:
    errors = validate_settings(settings)
    if errors:
        raise ValueError("; ".join(errors))
    target_day = target_day or datetime.now().date()
    starts, ends = _bounds(target_day, str(settings["sessionWindowStart"]), str(settings["sessionWindowEnd"]))
    tasks: list[dict[str, Any]] = []
    for account in accounts:
        count = random.randint(int(settings["sessionsPerDayMin"]), int(settings["sessionsPerDayMax"]))
        available_seconds = max(1, int((ends - starts).total_seconds()))
        for index in range(count):
            run_at = starts + timedelta(seconds=random.randint(0, available_seconds - 1))
            task_id = f"eng-{target_day.strftime('%Y%m%d')}-{account['accountId']}-{index + 1:02d}"
            tasks.append({
                "taskId": task_id,
                "accountId": account["accountId"],
                "scheduledAt": run_at.astimezone().isoformat(timespec="seconds"),
                "status": "scheduled",
                "retryCount": 0,
            })
    payload = {"date": target_day.isoformat(), "tasks": sorted(tasks, key=lambda item: item["scheduledAt"])}
    save_schedule(payload)
    return payload


def update_task(task_id: str, status: str, **values: Any) -> dict[str, Any]:
    payload = schedule_data()
    task = next((item for item in payload["tasks"] if item.get("taskId") == task_id), None)
    if task is None:
        raise ValueError(f"Unknown engagement task: {task_id}")
    task.update(values)
    task["status"] = status
    task["updatedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
    save_schedule(payload)
    return task
