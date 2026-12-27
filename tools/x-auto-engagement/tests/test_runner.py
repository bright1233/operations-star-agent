from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import runner
from app.runner import eligible, parse_clock, topic_search_url
from app import scheduler
from shared.profile_lock import ProfileBusyError, ProfileLock


class RunnerTests(unittest.TestCase):
    def test_parse_clock_rejects_invalid_clock(self) -> None:
        self.assertEqual(parse_clock("23:59"), (23, 59))
        with self.assertRaises(Exception):
            parse_clock("24:00")

    def test_topic_search_url_encodes_the_selected_topic(self) -> None:
        self.assertEqual(topic_search_url("quiet travel ideas"), "https://x.com/search?q=quiet+travel+ideas&src=typed_query&f=live")

    def test_eligibility_blocks_existing_and_promoted_posts(self) -> None:
        state = {"seenPostIds": ["seen"], "likedPostIds": ["liked"]}
        account = {"accountHandle": "me"}
        settings = {"excludedTextPatterns": ["giveaway"]}
        self.assertEqual(eligible({"id": "seen", "text": "hello"}, state, account, settings), "already_seen")
        self.assertEqual(eligible({"id": "ad", "text": "hello", "promoted": True}, state, account, settings), "promoted")
        self.assertEqual(eligible({"id": "liked", "text": "hello"}, state, account, settings), "already_liked")
        self.assertEqual(eligible({"id": "own", "text": "hello", "authorHandle": "me"}, state, account, settings), "own_post")
        self.assertEqual(eligible({"id": "excluded", "text": "new giveaway today"}, state, account, settings), "excluded_text")
        self.assertEqual(eligible({"id": "ok", "text": "a real post", "likeState": "like"}, state, account, settings), "eligible")

    def test_settings_validation_rejects_invalid_probability(self) -> None:
        settings = {
            "sessionsPerDayMin": 1, "sessionsPerDayMax": 2,
            "sessionDurationMinSeconds": 1, "sessionDurationMaxSeconds": 2,
            "scrollsPerSessionMin": 1, "scrollsPerSessionMax": 2,
            "dwellMinSeconds": 1, "dwellMaxSeconds": 2,
            "dailyLikeLimit": 1, "maxLikesPerSession": 1, "likeProbability": 1.1,
        }
        self.assertIn("likeProbability must be between 0 and 1", scheduler.validate_settings(settings))

    def test_plan_is_persisted_with_unique_account_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            original_runtime = scheduler.RUNTIME
            original_schedule = scheduler.SCHEDULE_PATH
            try:
                scheduler.RUNTIME = Path(temporary)
                scheduler.SCHEDULE_PATH = scheduler.RUNTIME / "schedule.json"
                settings = {
                    "sessionsPerDayMin": 2, "sessionsPerDayMax": 2,
                    "sessionDurationMinSeconds": 1, "sessionDurationMaxSeconds": 2,
                    "scrollsPerSessionMin": 1, "scrollsPerSessionMax": 2,
                    "dwellMinSeconds": 1, "dwellMaxSeconds": 2,
                    "dailyLikeLimit": 1, "maxLikesPerSession": 1, "likeProbability": 0.1,
                    "sessionWindowStart": "09:00", "sessionWindowEnd": "10:00",
                }
                plan = scheduler.generate_daily_plan([{"accountId": "one"}], settings, date(2026, 8, 28))
                self.assertEqual(len(plan["tasks"]), 2)
                self.assertTrue(scheduler.SCHEDULE_PATH.is_file())
                self.assertEqual({task["status"] for task in plan["tasks"]}, {"scheduled"})
            finally:
                scheduler.RUNTIME = original_runtime
                scheduler.SCHEDULE_PATH = original_schedule

    def test_profile_lock_blocks_second_owner(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            first = ProfileLock(Path(temporary), "profile-1", "engagement")
            first.acquire()
            try:
                with self.assertRaises(ProfileBusyError):
                    ProfileLock(Path(temporary), "profile-1", "post", timeout_seconds=0).acquire()
            finally:
                first.release()

    def test_task_control_pause_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "control.json"
            path.write_text('{"paused": true}', encoding="utf-8")
            original = runner.TASK_CONTROL_PATH
            try:
                runner.TASK_CONTROL_PATH = path
                self.assertTrue(runner.task_is_paused())
            finally:
                runner.TASK_CONTROL_PATH = original

    def test_reconfigured_task_starts_with_a_fresh_like_budget(self) -> None:
        state = {"taskUsage": {"engagement-195": {"revision": "old", "likedPostIds": ["prior-like"]}}}
        usage = runner.task_usage(state, {"taskId": "engagement-195", "taskRevision": "new"})
        self.assertEqual(usage["likedPostIds"], [])
        self.assertEqual(state["taskUsage"]["engagement-195"]["revision"], "new")

    def test_unified_managed_accounts_reads_engagement_tasks_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "tasks.json"
            path.write_text('{"tasks": [{"type": "engagement", "accountId": "managed"}, {"type": "reply", "accountId": "reply-only"}]}', encoding="utf-8")
            original = runner.UNIFIED_REGISTRY_PATH
            try:
                runner.UNIFIED_REGISTRY_PATH = path
                self.assertEqual(runner.unified_managed_accounts(), {"managed"})
            finally:
                runner.UNIFIED_REGISTRY_PATH = original

    def test_busy_profile_skips_before_browser_session(self) -> None:
        lock_dir = ROOT.parent / "runtime" / "profile-locks"
        holder = ProfileLock(lock_dir, "test-busy-profile", "post")
        holder.acquire()
        try:
            outcome = runner.run_session({"accountId": "test-busy", "profileId": "test-busy-profile"}, {"dailyLikeLimit": 1, "profileLockTimeoutSeconds": 0, "profileLockStaleMinutes": 30}, False)
            self.assertEqual(outcome["skipped"], "profile_busy")
        finally:
            holder.release()
