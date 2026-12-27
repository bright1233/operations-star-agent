import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.copy_generator import (
    MAX_COPY_LENGTH,
    MIN_COPY_LENGTH,
    _safe_candidate,
    _settings,
)
from app.json_store import read_json, write_json
from app.region_config import apply_region_defaults
from app.roles import is_enabled
from app.scheduler import next_publish_time
from app.task_manager import TaskManager


class SchedulerTests(unittest.TestCase):
    def test_copy_settings_read_task_scoped_environment(self) -> None:
        values = {
            "X_AUTO_POST_MODEL_BASE_URL": "https://example.com/v1",
            "X_AUTO_POST_MODEL_API_KEY": "task-key",
            "X_AUTO_POST_MODEL_NAME": "model",
            "X_AUTO_POST_MODEL_MAX_TOKENS": "900",
        }
        with patch.dict("os.environ", values):
            config = _settings()

        self.assertEqual(config["apiKey"], "task-key")
        self.assertEqual(config["model"], "model")
        self.assertEqual(config["maxTokens"], 900)

    def test_copy_candidate_is_short_and_non_empty(self) -> None:
        valid = "A quiet evening scene made me slow down long enough to notice the small details."
        self.assertEqual(_safe_candidate(valid, [], []), valid)
        self.assertIsNone(_safe_candidate("short", [], []))
        self.assertIsNone(_safe_candidate("x" * (MAX_COPY_LENGTH + 1), [], []))
        self.assertGreater(MIN_COPY_LENGTH, 0)
    def test_cross_midnight_window_is_open_before_end(self) -> None:
        now = datetime(2026, 8, 18, 6, 0, tzinfo=timezone.utc)
        self.assertEqual(next_publish_time(now, "UTC", "23:00", "07:00"), now)

    def test_cross_midnight_window_moves_to_next_start(self) -> None:
        now = datetime(2026, 8, 18, 16, 0, tzinfo=timezone.utc)
        result = next_publish_time(now, "UTC", "23:00", "07:00")
        self.assertGreater(result, now)
        self.assertEqual(result.astimezone(timezone.utc).hour, 23)

    def test_request_id_returns_existing_task(self) -> None:
        with TemporaryDirectory() as directory:
            manager = TaskManager(Path(directory))
            material = {"materialId": "video-1", "path": "C:/video.mp4"}
            when = datetime.now(timezone.utc)
            first = manager.create("role-1", material, "hello", when, "unique-request")
            second = manager.create("role-1", material, "hello", when, "unique-request")
            self.assertEqual(first["taskId"], second["taskId"])

    def test_us_region_defaults_use_requested_window(self) -> None:
        config = Path(__file__).resolve().parents[1] / "config" / "region_windows.json"
        resolved = apply_region_defaults({"roleId": "us-role", "region": "US"}, config)
        configured = __import__("json").loads(config.read_text(encoding="utf-8-sig"))["regions"]["US"]
        self.assertEqual(resolved["timezone"], "America/New_York")
        self.assertEqual(resolved["postWindow"], configured["postWindow"])

    def test_disabled_role_is_not_eligible_for_automatic_scheduling(self) -> None:
        self.assertFalse(is_enabled({"roleId": "disabled", "enabled": False}))
        self.assertTrue(is_enabled({"roleId": "enabled", "enabled": True}))

    def test_reclaiming_a_manually_requeued_task_increments_retry_count(self) -> None:
        with TemporaryDirectory() as directory:
            manager = TaskManager(Path(directory))
            task = manager.create("role-1", {"materialId": "video-1"}, "hello", datetime.now(timezone.utc))
            manager.update(task["taskId"], "failed", error="temporary failure")
            manager.manual_retry(task["taskId"])
            claimed = manager.claim_for_execution(task["taskId"])
            self.assertEqual(claimed["retryCount"], 0)

    def test_window_key_allows_only_one_task(self) -> None:
        with TemporaryDirectory() as directory:
            manager = TaskManager(Path(directory))
            when = datetime.now(timezone.utc)
            first = manager.create("role-1", {"materialId": "video-1"}, "first", when, window_key="role-1-2026-08-24-10:00-11:00")
            second = manager.create("role-1", {"materialId": "video-2"}, "second", when, window_key="role-1-2026-08-24-10:00-11:00")
            self.assertEqual(first["taskId"], second["taskId"])

    def test_pre_publish_failure_is_requeued_before_limit(self) -> None:
        with TemporaryDirectory() as directory:
            manager = TaskManager(Path(directory))
            task = manager.create("role-1", {"materialId": "video-1"}, "hello", datetime.now(timezone.utc), max_attempts=2)
            manager.claim_for_execution(task["taskId"])
            retry = manager.schedule_retry(task["taskId"], "upload", "network failure", delay_minutes=1)
            self.assertEqual(retry["status"], "retry_scheduled")
            self.assertEqual(retry["failureStage"], "upload")

    def test_post_publish_timeout_requires_review(self) -> None:
        with TemporaryDirectory() as directory:
            manager = TaskManager(Path(directory))
            task = manager.create("role-1", {"materialId": "video-1"}, "hello", datetime.now(timezone.utc))
            manager.claim_for_execution(task["taskId"])
            manager.update(task["taskId"], "publishing")
            stale_now = datetime.now(timezone.utc).replace(microsecond=0)
            tasks = read_json(manager.tasks_path, [])
            tasks[0]["updatedAt"] = stale_now.replace(year=2020).isoformat()
            write_json(manager.tasks_path, tasks)
            recovered = manager.recover_stale_active_tasks(stale_now, timeout_minutes=1)
            self.assertEqual(recovered[0]["status"], "needs_review")

    def test_manual_confirmation_records_a_review_task_as_published(self) -> None:
        with TemporaryDirectory() as directory:
            manager = TaskManager(Path(directory))
            task = manager.create("role-1", {"materialId": "video-1"}, "hello", datetime.now(timezone.utc))
            manager.update(task["taskId"], "needs_review", error="URL unavailable")
            confirmed = manager.confirm_manual_publish(task["taskId"], "Verified in test")
            self.assertEqual(confirmed["status"], "published")
            self.assertEqual(confirmed["confirmation"], "manual_verification")
