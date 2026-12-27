"""Run bounded X browsing sessions through BitBrowser CDP.

Dry-run is the default. A real like requires both ``allowLive: true`` in the
settings file and the explicit ``--live`` command line switch.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

from app.bitbrowser_client import ensure_profile
from app.json_store import read_json, write_json
from app.profile_lock import ProfileBusyError, acquire_profile_lock
from app.scheduler import account_is_paused, generate_daily_plan, schedule_data, update_task, validate_settings


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
RUNTIME = Path(os.environ.get("X_AGENT_OPS_RUNTIME_ROOT", str(ROOT / "runtime"))).expanduser()
SETTINGS_PATH = ROOT / "config" / "settings.json"
OVERRIDES_PATH = Path(os.environ.get("X_AGENT_OPS_OVERRIDES_PATH", str(ROOT / "config" / "account_overrides.json"))).expanduser()
UNIFIED_REGISTRY_PATH = Path(os.environ.get("X_AGENT_OPS_REGISTRY_PATH", str(RUNTIME / "unified_tasks.json"))).expanduser()
PAGE_SCRIPT = (ROOT / "browser" / "x_engagement_automation.js").read_text(encoding="utf-8")
EVENT_MIRROR: Path | None = None
TASK_CONTROL_PATH: Path | None = None


def event_message(name: str, data: dict[str, Any]) -> str:
    if name == "session_completed":
        return f"Engagement session completed: seen={data.get('seen', 0)} liked={data.get('liked', 0)} wouldLike={data.get('wouldLike', 0)}"
    if name == "session_started":
        return f"Engagement session started: duration={data.get('durationSeconds', 0)}s"
    if name == "like_confirmed":
        return "Like confirmed by X"
    if name == "would_like":
        return "Dry-run like candidate recorded"
    if name == "session_skipped":
        return f"Engagement session skipped: {data.get('reason', 'unknown')}"
    if name == "session_failed":
        return f"Engagement session failed: {data.get('error', 'unknown')}"
    return name.replace("_", " ")


def event(account_id: str, name: str, **data: Any) -> None:
    path = RUNTIME / account_id / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"), "event": name, "message": event_message(name, data), **data}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    if EVENT_MIRROR is not None:
        EVENT_MIRROR.parent.mkdir(parents=True, exist_ok=True)
        mirrored = {**record, "accountId": account_id}
        with EVENT_MIRROR.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(mirrored, ensure_ascii=False) + "\n")


def update_external_plan(plan_path: Path, session_id: str, status: str, **values: Any) -> None:
    """Update the unified console's one-session plan without owning its schedule."""
    payload = read_json(plan_path, {})
    for session in payload.get("sessions", []):
        if session.get("sessionId") == session_id:
            session.update(values)
            session["status"] = status
            session["updatedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
            write_json(plan_path, payload)
            return
    raise ValueError(f"Unknown engagement session: {session_id}")


def external_session(plan_path: Path, session_id: str) -> dict[str, Any]:
    payload = read_json(plan_path, {})
    session = next((item for item in payload.get("sessions", []) if item.get("sessionId") == session_id), None)
    if not isinstance(session, dict):
        raise ValueError(f"Unknown engagement session: {session_id}")
    return session


def task_is_paused() -> bool:
    return bool(TASK_CONTROL_PATH and read_json(TASK_CONTROL_PATH, {}).get("paused", False))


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
    now = datetime.now()
    starts = now.replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)
    ends = now.replace(hour=end_hour, minute=end_minute, second=0, microsecond=0)
    if ends <= starts:
        ends += timedelta(days=1)
    # For an overnight interval during its after-midnight portion, the start
    # belongs to yesterday rather than later today.
    if end <= start and now < ends and now.time() < datetime.strptime(end, "%H:%M").time():
        starts -= timedelta(days=1)
        ends -= timedelta(days=1)
    return starts, ends


def load_accounts(settings: dict[str, Any], requested: list[str]) -> list[dict[str, Any]]:
    registry_path = Path(str(settings["accountRegistryPath"]))
    if not registry_path.is_absolute():
        registry_path = (ROOT / registry_path).resolve()
    registry = read_json(registry_path, {})
    overrides = read_json(OVERRIDES_PATH, {}).get("accounts", {})
    accounts: list[dict[str, Any]] = []
    for configured in registry.get("accounts", []):
        account_id = str(configured.get("accountId", ""))
        override = overrides.get(account_id, {})
        if not account_id or override.get("enabled", True) is False:
            continue
        accounts.append({**configured, **override, "accountId": account_id})
    by_id = {account["accountId"]: account for account in accounts}
    if not requested:
        return accounts
    missing = [account_id for account_id in requested if account_id not in by_id]
    if missing:
        raise ValueError(f"Unknown or disabled account: {', '.join(missing)}")
    return [by_id[account_id] for account_id in requested]


def unified_managed_accounts() -> set[str]:
    registry = read_json(UNIFIED_REGISTRY_PATH, {})
    return {
        str(task.get("accountId"))
        for task in registry.get("tasks", [])
        if task.get("type") == "engagement" and task.get("accountId")
    }


def state_path(account_id: str) -> Path:
    return RUNTIME / account_id / "state.json"


def load_state(account_id: str) -> dict[str, Any]:
    today = datetime.now().date().isoformat()
    state = read_json(state_path(account_id), {})
    if state.get("date") != today:
        state = {"date": today, "seenPostIds": [], "likedPostIds": [], "sessions": 0}
    state.setdefault("seenPostIds", [])
    state.setdefault("likedPostIds", [])
    state.setdefault("sessions", 0)
    state.setdefault("taskUsage", {})
    return state


def save_state(account_id: str, state: dict[str, Any]) -> None:
    state["seenPostIds"] = state["seenPostIds"][-2000:]
    state["likedPostIds"] = state["likedPostIds"][-1000:]
    for usage in state.get("taskUsage", {}).values():
        if isinstance(usage, dict) and isinstance(usage.get("likedPostIds"), list):
            usage["likedPostIds"] = usage["likedPostIds"][-1000:]
    write_json(state_path(account_id), state)


def task_usage(state: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """Return usage for this task revision without forgetting account-wide likes."""
    task_id = str(settings.get("taskId", "standalone"))
    revision = str(settings.get("taskRevision", ""))
    usages = state.setdefault("taskUsage", {})
    usage = usages.get(task_id)
    if not isinstance(usage, dict) or usage.get("revision") != revision:
        usage = {"revision": revision, "likedPostIds": []}
        usages[task_id] = usage
    usage.setdefault("likedPostIds", [])
    return usage


def find_chromedriver(settings: dict[str, Any]) -> Path:
    configured = str(settings.get("bitBrowserChromeDriverPath", "")).strip()
    candidates = [Path(configured)] if configured else []
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        candidates.append(Path(appdata) / "BitBrowser" / "chromedriver" / "148" / "chromedriver.exe")
    for path in candidates:
        if path.is_file():
            return path
    raise RuntimeError("BitBrowser ChromeDriver was not found; set bitBrowserChromeDriverPath in config/settings.json")


def connect_driver(cdp_url: str, settings: dict[str, Any]) -> Any:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service

    options = Options()
    options.add_experimental_option("debuggerAddress", cdp_url.removeprefix("http://").removeprefix("https://"))
    return webdriver.Chrome(service=Service(str(find_chromedriver(settings))), options=options)


def cdp_value(driver: Any, expression: str, await_promise: bool = False, timeout: int = 30000) -> Any:
    result = driver.execute_cdp_cmd(
        "Runtime.evaluate",
        {"expression": expression, "returnByValue": True, "awaitPromise": await_promise, "timeout": timeout},
    )
    if "exceptionDetails" in result:
        raise RuntimeError(json.dumps(result["exceptionDetails"], ensure_ascii=False)[:600])
    return (result.get("result") or {}).get("value")


def inject(driver: Any) -> None:
    cdp_value(driver, PAGE_SCRIPT)


def cdp_click(driver: Any, x: int, y: int) -> None:
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})


def topic_search_url(topic: str) -> str:
    return f"https://x.com/search?q={quote_plus(topic)}&src=typed_query&f=live"


def eligible(post: dict[str, Any], state: dict[str, Any], account: dict[str, Any], settings: dict[str, Any]) -> str:
    if not post.get("id") or post["id"] in state["seenPostIds"]:
        return "already_seen"
    if post.get("promoted"):
        return "promoted"
    if post.get("likeState") == "unlike" or post["id"] in state["likedPostIds"]:
        return "already_liked"
    if not str(post.get("text", "")).strip():
        return "no_text"
    handle = str(account.get("accountHandle", "")).lstrip("@").lower()
    if handle and str(post.get("authorHandle", "")).lower() == handle:
        return "own_post"
    text = str(post.get("text", "")).lower()
    if any(pattern.lower() in text for pattern in settings.get("excludedTextPatterns", [])):
        return "excluded_text"
    return "eligible"


def run_session(account: dict[str, Any], settings: dict[str, Any], live: bool) -> dict[str, Any]:
    account_id = account["accountId"]
    if task_is_paused():
        event(account_id, "session_skipped", reason="task_paused")
        return {"seen": 0, "liked": 0, "wouldLike": 0, "skipped": "task_paused"}
    if account_is_paused(account_id):
        event(account_id, "session_skipped", reason="paused")
        return {"seen": 0, "liked": 0, "wouldLike": 0, "skipped": "paused"}
    profile_id = str(account["profileId"])
    state = load_state(account_id)
    usage = task_usage(state, settings)
    daily_limit = max(0, int(account.get("dailyLikeLimit", settings.get("dailyLikeLimit", 0))))
    remaining = max(0, daily_limit - len(usage["likedPostIds"]))
    if remaining <= 0:
        event(account_id, "like_budget_exhausted", dailyLimit=daily_limit, taskId=settings.get("taskId", "standalone"))

    try:
        with acquire_profile_lock(
            WORKSPACE / "runtime" / "profile-locks",
            profile_id,
            "engagement",
            float(settings.get("profileLockTimeoutSeconds", 1)),
            int(settings.get("profileLockStaleMinutes", 30)),
            account_id,
        ):
            return _run_locked_session(account, settings, state, usage, live, remaining)
    except ProfileBusyError:
        event(account_id, "session_skipped", reason="profile_busy", profileId=profile_id)
        return {"seen": 0, "liked": 0, "wouldLike": 0, "skipped": "profile_busy"}


def _run_locked_session(account: dict[str, Any], settings: dict[str, Any], state: dict[str, Any], usage: dict[str, Any], live: bool, remaining: int) -> dict[str, Any]:
    account_id = account["accountId"]
    driver = None
    result = {"seen": 0, "liked": 0, "wouldLike": 0, "opened": 0, "followed": 0}
    try:
        cdp_url = ensure_profile(str(settings["bitBrowserApiUrl"]), str(account["profileId"]))
        driver = connect_driver(cdp_url, settings)
        driver.switch_to.new_window("tab")
        plan = settings.get("engagementPlan") or {}
        topic = str(plan.get("topic") or "").strip()
        result["topic"] = topic
        driver.get(topic_search_url(topic) if topic else str(settings.get("homeUrl", "https://x.com/home")))
        time.sleep(random.uniform(3, 6))
        inject(driver)

        duration = random.randint(int(settings["sessionDurationMinSeconds"]), int(settings["sessionDurationMaxSeconds"]))
        scrolls = random.randint(int(settings["scrollsPerSessionMin"]), int(settings["scrollsPerSessionMax"]))
        like_budget = min(remaining, max(0, int(settings.get("maxLikesPerSession", 1))))
        follow_budget = max(0, int(plan.get("dailyFollowLimit", settings.get("dailyFollowLimit", 0))))
        deadline = time.monotonic() + duration
        event(account_id, "topic_selected", topic=topic, topicId=plan.get("topicId"))
        event(account_id, "session_started", live=live, durationSeconds=duration, scrolls=scrolls, cdpUrl=cdp_url, topic=topic)

        for scroll_index in range(scrolls):
            if task_is_paused():
                event(account_id, "session_stopped", reason="task_paused", scrollIndex=scroll_index)
                result["skipped"] = "task_paused"
                break
            if time.monotonic() >= deadline:
                break
            posts = cdp_value(driver, "window.__xAutoEngagement.visiblePosts()") or []
            for post in posts:
                reason = eligible(post, state, account, settings)
                if post.get("id") not in state["seenPostIds"]:
                    state["seenPostIds"].append(post["id"])
                    result["seen"] += 1
                if reason != "eligible":
                    event(account_id, "post_skipped", tweetId=post.get("id"), reason=reason)
                    continue
                if random.random() < float(plan.get("openDetailProbability", settings.get("openDetailProbability", 0))):
                    detail_url = str(post.get("url") or "")
                    if detail_url:
                        driver.get(detail_url); time.sleep(random.uniform(1.5, 3.5)); result["opened"] += 1
                        event(account_id, "detail_opened", tweetId=post["id"], url=detail_url)
                        if topic:
                            driver.get(topic_search_url(topic)); time.sleep(random.uniform(1.5, 3.0)); inject(driver)
                        continue
                if live and bool(plan.get("followEnabled", False)) and follow_budget > 0 and random.random() < float(plan.get("followProbability", 0)):
                    info = cdp_value(driver, f"window.__xAutoEngagement.getFollowInfo({json.dumps(str(post['id']))})") or {}
                    author = str(post.get("authorHandle") or "").lstrip("@")
                    profile_page = False
                    if not info.get("ok") and author:
                        driver.get(f"https://x.com/{quote(author)}"); time.sleep(random.uniform(1.5, 3.0)); inject(driver)
                        info = cdp_value(driver, "window.__xAutoEngagement.getProfileFollowInfo()") or {}
                        profile_page = True
                    if info.get("ok"):
                        cdp_click(driver, int(info["x"]), int(info["y"])); time.sleep(1.0)
                        confirmed = bool(cdp_value(driver, "window.__xAutoEngagement.isProfileFollowing()")) if profile_page else bool(cdp_value(driver, f"window.__xAutoEngagement.isFollowing({json.dumps(str(post['id']))})"))
                        if confirmed:
                            result["followed"] += 1; follow_budget -= 1
                            event(account_id, "follow_confirmed", tweetId=post["id"], author=author, url=post.get("url", ""))
                        else:
                            event(account_id, "follow_unconfirmed", tweetId=post["id"], author=author)
                    else:
                        event(account_id, "follow_skipped", tweetId=post["id"], reason=info.get("error", "follow_info_failed"))
                    if profile_page and topic:
                        driver.get(topic_search_url(topic)); time.sleep(random.uniform(1.5, 3.0)); inject(driver)
                if like_budget <= 0:
                    event(account_id, "post_skipped", tweetId=post["id"], reason="session_like_limit_reached")
                    continue
                if random.random() >= float(settings.get("likeProbability", 0)):
                    event(account_id, "post_skipped", tweetId=post["id"], reason="probability_not_selected")
                    continue
                if not live:
                    result["wouldLike"] += 1
                    like_budget -= 1
                    event(account_id, "would_like", tweetId=post["id"], url=post.get("url", ""))
                    continue
                info = cdp_value(driver, f"window.__xAutoEngagement.getLikeInfo({json.dumps(str(post['id']))})") or {}
                if not info.get("ok"):
                    event(account_id, "like_skipped", tweetId=post["id"], reason=info.get("error", "like_info_failed"))
                    continue
                cdp_click(driver, int(info["x"]), int(info["y"]))
                time.sleep(1.0)
                confirmed = bool(cdp_value(driver, f"window.__xAutoEngagement.isLiked({json.dumps(str(post['id']))})"))
                if confirmed:
                    state["likedPostIds"].append(post["id"])
                    usage["likedPostIds"].append(post["id"])
                    result["liked"] += 1
                    like_budget -= 1
                    event(account_id, "like_confirmed", tweetId=post["id"], url=post.get("url", ""))
                else:
                    # Do not retry an unconfirmed click: an automatic retry can
                    # turn an already-liked post back into an unlike action.
                    event(account_id, "like_unconfirmed", tweetId=post["id"], url=post.get("url", ""))
                if random.random() < float(plan.get("openDetailProbability", settings.get("openDetailProbability", 0))):
                    detail_url = str(post.get("url") or "")
                    if detail_url:
                        driver.get(detail_url); time.sleep(random.uniform(1.5, 3.5)); result["opened"] += 1
                        event(account_id, "detail_opened", tweetId=post["id"], url=detail_url)
                        if topic:
                            driver.get(topic_search_url(topic)); time.sleep(random.uniform(1.5, 3.0)); inject(driver)
                if live and bool(plan.get("followEnabled", False)) and follow_budget > 0 and random.random() < float(plan.get("followProbability", 0)):
                    info = cdp_value(driver, f"window.__xAutoEngagement.getFollowInfo({json.dumps(str(post['id']))})") or {}
                    if info.get("ok"):
                        cdp_click(driver, int(info["x"]), int(info["y"])); time.sleep(1.0)
                        if bool(cdp_value(driver, f"window.__xAutoEngagement.isFollowing({json.dumps(str(post['id']))})")):
                            result["followed"] += 1; follow_budget -= 1
                            event(account_id, "follow_confirmed", tweetId=post["id"], author=post.get("authorHandle", ""), url=post.get("url", ""))
                        else:
                            event(account_id, "follow_unconfirmed", tweetId=post["id"], author=post.get("authorHandle", ""))
                    else:
                        event(account_id, "follow_skipped", tweetId=post["id"], reason=info.get("error", "follow_info_failed"))
            amount = random.randint(650, 1100)
            cdp_value(driver, f"window.__xAutoEngagement.scrollByAmount({amount})")
            time.sleep(random.uniform(float(settings["dwellMinSeconds"]), float(settings["dwellMaxSeconds"])))

        state["sessions"] = int(state.get("sessions", 0)) + 1
        save_state(account_id, state)
        event(account_id, "session_completed", **result)
        return result
    except Exception as error:
        event(account_id, "session_failed", error=str(error))
        raise
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


def session_starts(starts: datetime, ends: datetime, settings: dict[str, Any]) -> list[datetime]:
    count = random.randint(int(settings["sessionsPerDayMin"]), int(settings["sessionsPerDayMax"]))
    now = datetime.now()
    lower = max(now, starts)
    if lower >= ends:
        return []
    span = max(1, int((ends - lower).total_seconds()))
    return sorted(lower + timedelta(seconds=random.randint(0, span - 1)) for _ in range(count))


def main() -> int:
    parser = argparse.ArgumentParser(description="Run X browsing and optional like sessions through BitBrowser.")
    parser.add_argument("--account", action="append", default=[], help="accountId; repeat to select accounts")
    parser.add_argument("--window-start", default="00:00", help="HH:MM")
    parser.add_argument("--window-end", default="23:59", help="HH:MM")
    parser.add_argument("--single-session", action="store_true", help="Run one session immediately instead of planning a window")
    parser.add_argument("--generate-plan", action="store_true", help="Persist today's session plan and exit")
    parser.add_argument("--run-due", action="store_true", help="Run scheduled sessions that are due now")
    parser.add_argument("--replace-plan", action="store_true", help="Allow --generate-plan to replace today's existing plan")
    parser.add_argument("--task-id", help="Unified console task identifier")
    parser.add_argument("--session-id", help="Unified console session identifier")
    parser.add_argument("--settings-file", help="Task-specific settings written by the unified console")
    parser.add_argument("--event-file", help="Mirror events into the unified console task log")
    parser.add_argument("--plan-file", help="Unified console task plan to update on completion")
    parser.add_argument("--control-file", help="Unified console task control file")
    parser.add_argument("--max-retries", type=int, default=2, help="Maximum Profile-busy reschedules for a unified session")
    parser.add_argument("--standalone", action="store_true", help="Use the legacy standalone runner for development or emergency operations")
    parser.add_argument("--live", action="store_true", help="Allow actual likes when config allowLive is also true")
    args = parser.parse_args()

    global EVENT_MIRROR, TASK_CONTROL_PATH
    EVENT_MIRROR = Path(args.event_file).resolve() if args.event_file else None
    TASK_CONTROL_PATH = Path(args.control_file).resolve() if args.control_file else None
    settings = read_json(Path(args.settings_file), {}) if args.settings_file else read_json(SETTINGS_PATH, {})
    errors = validate_settings(settings)
    if errors:
        parser.error("Invalid settings: " + "; ".join(errors))
    live = bool(args.live and settings.get("allowLive", False))
    if args.live and not live:
        parser.error("Live mode is disabled: set allowLive to true in config/settings.json first")
    try:
        accounts = load_accounts(settings, args.account)
        starts, ends = window_bounds(args.window_start, args.window_end)
    except (KeyError, ValueError, OSError, json.JSONDecodeError) as error:
        parser.error(str(error))
    if not accounts:
        parser.error("No enabled accounts were found")
    if args.task_id and args.standalone:
        parser.error("--task-id unified sessions cannot use --standalone")
    standalone_action = bool(args.single_session or args.generate_plan or args.run_due)
    if standalone_action and not args.task_id:
        if not args.standalone:
            parser.error("Standalone execution is disabled by default; use the unified console or pass --standalone for development/emergency use")
        managed = unified_managed_accounts()
        conflicts = [account["accountId"] for account in accounts if account["accountId"] in managed]
        if conflicts:
            parser.error("These accounts are managed by the unified console: " + ", ".join(conflicts))
    if live:
        missing_handles = [account["accountId"] for account in accounts if not str(account.get("accountHandle", "")).strip()]
        if missing_handles:
            parser.error("Live mode requires accountHandle for: " + ", ".join(missing_handles))
        allowed_live_accounts = {str(account_id) for account_id in settings.get("liveAllowedAccountIds", [])}
        not_allowed = [account["accountId"] for account in accounts if account["accountId"] not in allowed_live_accounts]
        if not_allowed:
            parser.error("Live mode is not approved for: " + ", ".join(not_allowed))

    if args.generate_plan:
        existing = schedule_data()
        if existing.get("date") == datetime.now().date().isoformat() and existing.get("tasks") and not args.replace_plan:
            parser.error("Today's plan already exists; use --replace-plan only after reviewing it")
        plan = generate_daily_plan(accounts, settings)
        print(f"Generated {len(plan['tasks'])} scheduled engagement sessions for {plan['date']}")
        return 0

    if args.run_due:
        by_id = {account["accountId"]: account for account in accounts}
        now = datetime.now().astimezone()
        due = [
            task for task in schedule_data()["tasks"]
            if task.get("status") in {"scheduled", "retry_scheduled"}
            and datetime.fromisoformat(str(task["scheduledAt"])).astimezone() <= now
        ]
        for task in due:
            account = by_id.get(str(task.get("accountId")))
            if account is None:
                update_task(task["taskId"], "skipped", reason="account_disabled_or_missing")
                continue
            if account_is_paused(account["accountId"]):
                update_task(task["taskId"], "skipped", reason="paused")
                continue
            update_task(task["taskId"], "running")
            try:
                outcome = run_session(account, settings, live)
                if outcome.get("skipped") == "profile_busy" and int(task.get("retryCount", 0)) < 2:
                    retry_at = datetime.now().astimezone() + timedelta(minutes=random.randint(5, 15))
                    update_task(task["taskId"], "retry_scheduled", retryCount=int(task.get("retryCount", 0)) + 1, scheduledAt=retry_at.isoformat(timespec="seconds"), reason="profile_busy")
                    print(f"{account['accountId']}: rescheduled {task['taskId']} because the Profile is busy")
                    continue
                if outcome.get("skipped"):
                    update_task(task["taskId"], "skipped", reason=outcome["skipped"], outcome=outcome)
                    continue
                update_task(task["taskId"], "completed", outcome=outcome)
                print(f"{account['accountId']}: completed {task['taskId']}")
            except Exception as error:
                update_task(task["taskId"], "failed", error=str(error))
                print(f"{account['accountId']}: failed: {error}", file=sys.stderr)
        return 0

    if args.session_id:
        if not args.task_id or not args.plan_file or len(accounts) != 1:
            parser.error("--session-id requires --task-id, --plan-file, and exactly one --account")
        account = accounts[0]
        try:
            outcome = run_session(account, settings, live)
            if outcome.get("skipped") == "profile_busy":
                current = external_session(Path(args.plan_file), args.session_id)
                retries = int(current.get("retryCount", 0))
                if retries < max(0, args.max_retries):
                    retry_at = datetime.now().astimezone() + timedelta(minutes=random.randint(5, 15))
                    update_external_plan(Path(args.plan_file), args.session_id, "retry_scheduled", retryCount=retries + 1, scheduledAt=retry_at.isoformat(timespec="seconds"), reason="profile_busy")
                else:
                    update_external_plan(Path(args.plan_file), args.session_id, "skipped", reason="profile_busy_retry_limit", outcome=outcome)
            elif outcome.get("skipped"):
                update_external_plan(Path(args.plan_file), args.session_id, "skipped", outcome=outcome, reason=outcome["skipped"])
            else:
                update_external_plan(Path(args.plan_file), args.session_id, "completed", outcome=outcome)
            return 0
        except Exception as error:
            update_external_plan(Path(args.plan_file), args.session_id, "failed", error=str(error))
            print(f"{account['accountId']}: failed: {error}", file=sys.stderr)
            return 1

    plans = [datetime.now()] if args.single_session else session_starts(starts, ends, settings)
    outcomes: list[dict[str, Any]] = []
    for starts_at in plans:
        delay = (starts_at - datetime.now()).total_seconds()
        if delay > 0:
            time.sleep(delay)
        for account in accounts:
            try:
                outcome = run_session(account, settings, live)
                outcomes.append(outcome)
                if outcome.get("skipped"):
                    print(f"{account['accountId']}: skipped={outcome['skipped']}")
                else:
                    print(f"{account['accountId']}: seen={outcome['seen']} liked={outcome['liked']} wouldLike={outcome['wouldLike']}")
            except Exception as error:
                print(f"{account['accountId']}: failed: {error}", file=sys.stderr)
                outcomes.append({"error": str(error)})

    # The unified console reads this final line to determine the terminal
    # result. Keep the human-readable output above for legacy operators.
    if outcomes and all(item.get("skipped") == "profile_busy" for item in outcomes):
        print(json.dumps({"status": "skipped", "reason": "profile_busy"}, ensure_ascii=False))
        return 0
    failures = [item for item in outcomes if item.get("error")]
    if failures:
        print(json.dumps({"status": "failed", "error": str(failures[0]["error"])}, ensure_ascii=False))
        return 1
    metrics = {key: sum(int(item.get(key, 0) or 0) for item in outcomes) for key in ("seen", "liked", "opened", "followed")}
    topic = next((str(item.get("topic", "")) for item in outcomes if item.get("topic")), "")
    print(json.dumps({"status": "completed", "summary": "Engagement session completed", "metrics": metrics, "topic": topic}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
