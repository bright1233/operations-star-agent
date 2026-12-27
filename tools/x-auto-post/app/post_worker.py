from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from app.task_manager import TaskManager
from browser.bitbrowser_client import ensure_profile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
AUTOMATION_SCRIPT = PROJECT_ROOT / "browser" / "x_post_automation.js"
WORKSPACE_ROOT = PROJECT_ROOT.parent
RUNTIME_ROOT = Path(os.environ.get("X_AUTO_POST_RUNTIME_ROOT", str(WORKSPACE_ROOT / "runtime"))).expanduser()
sys.path.insert(0, str(WORKSPACE_ROOT))
from shared.profile_lock import ProfileBusyError, acquire_profile_lock


class TaskCancelledError(RuntimeError):
    """Raised when the Web controller requests a cooperative task stop."""


def _raise_if_cancel_requested() -> None:
    if (RUNTIME_ROOT.parent / "cancel.requested").is_file():
        raise TaskCancelledError("Cancelled by the Web task controller.")


def _value(result: dict[str, Any]) -> Any:
    return result.get("result", {}).get("value")


def _click(driver: Any, x: int, y: int) -> None:
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none"})
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})


def _find_chromedriver(settings: dict[str, Any]) -> Path:
    explicit = str(settings.get("bitBrowserChromeDriverPath", "")).strip()
    if explicit and Path(explicit).is_file():
        return Path(explicit)
    appdata = Path(os.environ.get("APPDATA", ""))
    candidates = sorted((appdata / "BitBrowser" / "chromedriver").glob("**/chromedriver.exe"), reverse=True)
    if not candidates:
        raise RuntimeError("BitBrowser ChromeDriver was not found; set bitBrowserChromeDriverPath in config/settings.json")
    return candidates[0]


def _validate_driver(path: Path) -> Path:
    if not path.is_file() or path.stat().st_size < 1024:
        raise RuntimeError(f"ChromeDriver is unavailable: {path}")
    if not os.access(path, os.R_OK | os.X_OK):
        raise RuntimeError(f"ChromeDriver is not executable: {path}")
    return path


def _connect_driver(cdp_url: str, settings: dict[str, Any]) -> Any:
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except ImportError as error:
        raise RuntimeError("selenium is required to run a browser posting task") from error
    options = Options()
    options.add_experimental_option("debuggerAddress", cdp_url.removeprefix("http://").removeprefix("https://"))
    # Selenium Manager selects a compatible driver when one is available. It
    # avoids stale BitBrowser driver copies with broken Windows permissions.
    try:
        return webdriver.Chrome(options=options)
    except Exception as manager_error:  # noqa: BLE001
        try:
            return webdriver.Chrome(service=Service(str(_validate_driver(_find_chromedriver(settings)))), options=options)
        except Exception as driver_error:  # noqa: BLE001
            raise RuntimeError(f"浏览器驱动不可用：自动匹配失败（{manager_error}）；本地驱动失败（{driver_error}）") from driver_error


def _inject(driver: Any) -> None:
    source = AUTOMATION_SCRIPT.read_text(encoding="utf-8")
    driver.execute_cdp_cmd("Runtime.evaluate", {"expression": source, "awaitPromise": True, "returnByValue": True, "timeout": 30000})


def _evaluate_json(driver: Any, expression: str, timeout: int = 30000) -> dict[str, Any]:
    result = driver.execute_cdp_cmd("Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True, "timeout": timeout})
    raw = _value(result)
    return json.loads(raw) if isinstance(raw, str) else (raw or {})


def _upload_media(driver: Any, path: str, timeout_seconds: int) -> None:
    from selenium.webdriver.common.by import By

    marked = _value(driver.execute_cdp_cmd("Runtime.evaluate", {"expression": "window.__xAutoPost.markMediaInput()", "returnByValue": True})) or {}
    if marked.get("error"):
        raise RuntimeError(marked["error"])
    target = driver.find_element(By.CSS_SELECTOR, 'input[data-x-auto-post-media="1"]')
    target.send_keys(path)
    deadline = time.monotonic() + timeout_seconds
    preview_seen_at: float | None = None
    while time.monotonic() < deadline:
        _raise_if_cancel_requested()
        state = _value(driver.execute_cdp_cmd("Runtime.evaluate", {"expression": "window.__xAutoPost.getMediaUploadState()", "returnByValue": True})) or {}
        if state.get("state") == "failed":
            raise RuntimeError(str(state.get("error", "X reported a media upload failure")))
        if state.get("state") == "preview_ready":
            preview_seen_at = preview_seen_at or time.monotonic()
            # A preview can appear before X has finished validating a video.
            if time.monotonic() - preview_seen_at >= 10:
                return
        else:
            preview_seen_at = None
        time.sleep(0.5)
    raise RuntimeError("media upload did not reach a stable preview before timeout")


def _recent_posts(driver: Any) -> list[dict[str, str]]:
    value = _value(driver.execute_cdp_cmd("Runtime.evaluate", {"expression": "window.__xAutoPost.getRecentPosts()", "returnByValue": True}))
    return value if isinstance(value, list) else []


def _publish_evidence(driver: Any, text: str, previous_urls: list[str]) -> dict[str, Any]:
    expression = f"window.__xAutoPost.findNewPostEvidence({json.dumps(text)}, {json.dumps(previous_urls)})"
    value = _value(driver.execute_cdp_cmd("Runtime.evaluate", {"expression": expression, "returnByValue": True}))
    return value if isinstance(value, dict) else {}


def execute_task(task: dict[str, Any], role: dict[str, Any], settings: dict[str, Any], manager: TaskManager, live: bool) -> dict[str, Any]:
    """Run one task. Publishing is impossible unless the caller passes live=True."""
    task_id = task["taskId"]
    task = manager.claim_for_execution(task_id)
    api_url = str(settings.get("bitBrowserApiUrl", "http://127.0.0.1:54345"))
    driver = None
    stage = "browser"
    lock = acquire_profile_lock(
        RUNTIME_ROOT / "profile-locks",
        str(role["bitBrowserProfileId"]),
        "post",
        float(settings.get("profileLockTimeoutSeconds", 15)),
        int(settings.get("profileLockStaleMinutes", 30)),
        task_id,
    )
    try:
        lock.acquire()
        _raise_if_cancel_requested()
        cdp_url = ensure_profile(api_url, str(role["bitBrowserProfileId"]))
        driver = _connect_driver(cdp_url, settings)
        _raise_if_cancel_requested()
        handle = str(role.get("xAccount", "")).lstrip("@").strip()
        previous_urls: list[str] = []
        if live and handle:
            driver.get(f"https://x.com/{handle}")
            _inject(driver)
            previous_urls = [str(post.get("url", "")) for post in _recent_posts(driver) if post.get("url")]
        driver.switch_to.new_window("tab")
        driver.get("https://x.com/home")
        _inject(driver)
        _raise_if_cancel_requested()
        manager.update(task_id, "composing", cdpUrl=cdp_url, profileId=str(role["bitBrowserProfileId"]))

        stage = "composing"
        _raise_if_cancel_requested()
        fill = _evaluate_json(driver, f"(async () => {{ try {{ return JSON.stringify(await window.__xAutoPost.fillNewPost({{text: {json.dumps(task['text'])}}})); }} catch (error) {{ return JSON.stringify({{error: error.message}}); }} }})()")
        if fill.get("error"):
            raise RuntimeError(fill["error"])
        material_path = str(task.get("material", {}).get("path", ""))
        if material_path:
            stage = "upload"
            _raise_if_cancel_requested()
            manager.update(task_id, "uploading")
            _upload_media(driver, material_path, int(settings.get("mediaUploadTimeoutSeconds", 120)))

        if not live:
            return manager.update(task_id, "dry_run_complete", message="Composer filled; no publish click was allowed.")

        stage = "pre_publish"
        _raise_if_cancel_requested()
        manager.update(task_id, "publishing")
        submit: dict[str, Any] = {}
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            _raise_if_cancel_requested()
            media_state = _value(driver.execute_cdp_cmd("Runtime.evaluate", {"expression": "window.__xAutoPost.getMediaUploadState()", "returnByValue": True})) or {}
            if media_state.get("state") == "failed":
                raise RuntimeError(str(media_state.get("error", "X reported a media upload failure")))
            submit = _value(driver.execute_cdp_cmd("Runtime.evaluate", {"expression": "window.__xAutoPost.getSubmitInfo()", "returnByValue": True})) or {}
            if not submit.get("error"):
                break
            time.sleep(1)
        if submit.get("error"):
            raise RuntimeError(submit["error"])
        _raise_if_cancel_requested()
        _click(driver, int(submit["x"]), int(submit["y"]))
        stage = "post_publish_verify"
        confirmation = _evaluate_json(driver, f"(async () => JSON.stringify(await window.__xAutoPost.waitForConfirmation({int(settings.get('publishConfirmationTimeoutSeconds', 20)) * 1000})))()")
        if not confirmation.get("ok"):
            result = manager.update(task_id, "needs_review", failureStage=stage, error="Post click was not confirmed by X.")
            manager.add_alert("warning", "needs_review", result, result["error"])
            return result
        evidence: dict[str, Any] = {}
        if handle:
            driver.get(f"https://x.com/{handle}")
            for _ in range(6):
                _raise_if_cancel_requested()
                time.sleep(2)
                _inject(driver)
                evidence = _publish_evidence(driver, task["text"], previous_urls)
                if evidence.get("url"):
                    break
        if not evidence.get("url"):
            if confirmation.get("confirmed") == "toast":
                # X acknowledged the publish action. Treat the toast as final
                # confirmation when timeline indexing delays URL discovery.
                manager.record_publish(task, "", "toast_auto_confirmed")
                return manager.update(
                    task_id,
                    "published",
                    confirmation="toast_auto_confirmed",
                    publishEvidence={
                        "confirmation": "toast",
                        "statusId": "",
                        "url": "",
                        "timelineLookup": "not_found",
                    },
                )
            result = manager.update(task_id, "needs_review", failureStage=stage, error="X confirmed the click, but no unique newly published post URL was found.", publishEvidence={"confirmation": confirmation.get("confirmed", ""), "previousUrls": previous_urls})
            manager.add_alert("warning", "needs_review", result, result["error"])
            return result
        manager.record_publish(task, str(evidence["url"]), str(confirmation.get("confirmed", "")))
        return manager.update(task_id, "published", confirmation=confirmation.get("confirmed", ""), postUrl=evidence["url"], publishEvidence={"confirmation": confirmation.get("confirmed", ""), "statusId": evidence.get("statusId", ""), "url": evidence["url"]})
    except ProfileBusyError as error:
        return manager.schedule_retry(task_id, "profile_lock", str(error), int(settings.get("retryDelayMinutes", 5)))
    except TaskCancelledError as error:
        return manager.update(task_id, "cancelled", error=str(error))
    except Exception as error:
        if stage == "post_publish_verify":
            result = manager.update(task_id, "needs_review", failureStage=stage, error=str(error))
            manager.add_alert("warning", "needs_review", result, result["error"])
            return result
        return manager.schedule_retry(task_id, stage, str(error), int(settings.get("retryDelayMinutes", 5)))
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        lock.release()


if __name__ == "__main__":
    sys.exit("Run tasks through: python -m app.cli run --task <taskId>")
