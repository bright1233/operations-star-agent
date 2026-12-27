"""Selenium and Edge/Chromium CDP operations for X reply workflows."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.agent.model import get_structured_model_client
from app.core.config import settings
from app.services.browser_session import BrowserSessionError, open_selenium_profile

_COLLECT_SCRIPT = r"""return [...document.querySelectorAll('article[data-testid="tweet"]')].map((article) => {
  const links = [...article.querySelectorAll('a[href*="/status/"]')].map((node) => node.href);
  const url = links.find((item) => /\/status\/\d+/.test(item)) || '';
  const id = url.match(/\/status\/(\d+)/)?.[1] || '';
  const author = article.querySelector('[data-testid="User-Name"]')?.innerText || '';
  const handle = author.match(/@([A-Za-z0-9_]+)/)?.[1] || '';
  const metric = (name) => {
    const node = article.querySelector(`[data-testid="${name}"]`);
    const raw = (node?.getAttribute('aria-label') || node?.innerText || '').replace(/,/g, '');
    const match = raw.match(/([\d.]+)\s*([KMB])?/i);
    if (!match) return 0;
    const factor = { K: 1e3, M: 1e6, B: 1e9 }[(match[2] || '').toUpperCase()] || 1;
    return Math.round(Number(match[1]) * factor);
  };
  return {
    id, url,
    text: (article.querySelector('[data-testid="tweetText"]')?.innerText || '').trim(),
    author_handle: handle,
    author_name: author.replace(/@\S+/, '').trim(),
    published_at: article.querySelector('time')?.dateTime || '',
    likes: metric('like'), replies: metric('reply'), reposts: metric('retweet'),
  };
}).filter((item) => item.id && item.text && item.url);"""


def _normalized_handle(value: str) -> str:
    return str(value or "").strip().lstrip("@").lower()


def _page_requires_login(driver: Any) -> bool:
    url = str(getattr(driver, "current_url", "") or "").lower()
    if "i/flow/login" in url or "/login" in url:
        return True
    try:
        text = str(driver.find_element("tag name", "body").text or "").lower()
    except Exception:
        return False
    return "log in to x" in text or "sign in to x" in text or "create your account" in text


def _find_first(context: Any, selectors: tuple[str, ...]) -> Any | None:
    """Resolve a control through stable and fallback selectors.

    X changes data-testid values occasionally. Keeping the selector policy in
    one place lets the runner record a clear failure instead of scattering
    brittle selectors through the publish flow.
    """
    for selector in selectors:
        try:
            element = context.find_element("css selector", selector)
            if element is not None:
                return element
        except Exception:
            continue
    return None


def collect_candidates(
    *,
    profile_id: str,
    cdp_endpoint: str = "",
    account_handle: str = "",
    max_scrolls: int = 5,
    candidate_limit: int = 10,
) -> list[dict[str, Any]]:
    """Collect bounded home-timeline posts through the target account Profile."""
    from selenium.webdriver.support.ui import WebDriverWait

    driver = open_selenium_profile(profile_id, known_endpoint=cdp_endpoint)
    try:
        driver.get("https://x.com/home")
        try:
            WebDriverWait(driver, 18).until(
                lambda current: current.find_elements("css selector", 'article[data-testid="tweet"]')
                or _page_requires_login(current)
            )
        except Exception:
            if _page_requires_login(driver):
                raise BrowserSessionError("ACCOUNT_LOGIN_REQUIRED", "目标账号尚未登录 X。")
            raise BrowserSessionError("TIMELINE_LOAD_TIMEOUT", "X 时间线在限定时间内未加载。")
        if _page_requires_login(driver):
            raise BrowserSessionError("ACCOUNT_LOGIN_REQUIRED", "目标账号尚未登录 X。")

        own_handle = _normalized_handle(account_handle)
        records: dict[str, dict[str, Any]] = {}
        stagnant = 0
        for _ in range(max(1, min(int(max_scrolls), 20))):
            values = driver.execute_script(_COLLECT_SCRIPT) or []
            before = len(records)
            for item in values:
                if not isinstance(item, dict):
                    continue
                handle = _normalized_handle(item.get("author_handle"))
                if own_handle and handle == own_handle:
                    continue
                records[str(item["id"])] = item
                if len(records) >= max(1, min(int(candidate_limit), 100)):
                    break
            if len(records) >= candidate_limit:
                break
            driver.execute_script("window.scrollBy(0, Math.max(700, window.innerHeight * 0.85));")
            time.sleep(1.0)
            stagnant = stagnant + 1 if len(records) == before else 0
            if stagnant >= 3:
                break
        return list(records.values())[:candidate_limit]
    finally:
        driver.quit()


def create_reply_drafts(
    *,
    account: dict[str, Any],
    max_scrolls: int = 5,
    candidate_limit: int = 10,
) -> list[dict[str, Any]]:
    candidates = collect_candidates(
        profile_id=str(account.get("profile_id") or ""),
        cdp_endpoint=str(account.get("cdp_endpoint") or ""),
        account_handle=str(account.get("account_handle") or ""),
        max_scrolls=max_scrolls,
        candidate_limit=candidate_limit,
    )
    model = get_structured_model_client()
    if candidates and not model.enabled:
        raise BrowserSessionError("MODEL_NOT_CONFIGURED", "回复草案需要先配置可用的文案模型。")
    drafts: list[dict[str, Any]] = []
    for item in candidates:
        generated = model.generate_candidates(
            brief=(
                "Write one concise, natural, relevant English reply to this X post. "
                "Do not repeat it, invent facts, include links or hashtags, or ask for a follow.\n\n"
                f"Author: @{item.get('author_handle', '')}\nPost: {item.get('text', '')}"
            ),
            persona=str(account.get("persona") or "Friendly, thoughtful social-media operator."),
            language="English",
            count=1,
            max_length=260,
        )
        if generated is None or not generated.candidates:
            continue
        drafts.append(
            {
                "account_id": str(account.get("account_id") or ""),
                "target_post_id": str(item["id"]),
                "id": str(item["id"]),
                "url": str(item["url"]),
                "author_name": str(item.get("author_name") or "")[:160],
                "author_handle": str(item.get("author_handle") or "")[:120],
                "post_text": str(item.get("text") or "")[:1000],
                "english": generated.candidates[0],
                "chinese": "",
                "attach_photo": False,
            }
        )
    return drafts


def _click_via_cdp(driver: Any, element: Any) -> None:
    rect = driver.execute_script(
        "const r=arguments[0].getBoundingClientRect(); return {x:r.left+r.width/2,y:r.top+r.height/2};",
        element,
    )
    x, y = float(rect["x"]), float(rect["y"])
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none"})
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    driver.execute_cdp_cmd("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})


def _publish_one(driver: Any, draft: dict[str, Any]) -> tuple[bool, str]:
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait

    target_id = str(draft.get("target_post_id") or draft.get("id") or "").strip()
    url = str(draft.get("url") or "").strip()
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(draft.get("english") or "")).strip()
    if not target_id or not re.fullmatch(r"\d{5,30}", target_id) or not url.startswith("https://x.com/") or not text:
        return False, "草案缺少有效的目标帖子、链接或回复文案。"

    driver.get(url)
    wait = WebDriverWait(driver, 20)
    try:
        article = wait.until(
            lambda current: current.execute_script(
                "const id=arguments[0]; return [...document.querySelectorAll('article[data-testid=\"tweet\"]')]"
                ".find(a => [...a.querySelectorAll('a[href*=\"/status/\"]')].some(x => x.href.includes('/status/'+id))) || null;",
                target_id,
            )
        )
    except Exception:
        return False, "未能确认目标帖子页面已加载。"
    if article is None:
        return False, "目标帖子不存在或当前账号无权访问。"

    try:
        reply_button = _find_first(
            article,
            (
                '[data-testid="reply"]',
                '[aria-label="Reply"]',
                '[aria-label="回复"]',
                'button[title="Reply"]',
            ),
        )
        if reply_button is None:
            return False, "未找到目标帖子的回复按钮，可能是页面结构已变化。"
        _click_via_cdp(driver, reply_button)
        composer = wait.until(
            lambda current: _find_first(
                current,
                (
                    '[data-testid="tweetTextarea_0"]',
                    '[contenteditable="true"][role="textbox"]',
                    'div[contenteditable="true"]',
                ),
            )
        )
        if composer is None:
            return False, "未找到回复输入框，可能是页面结构已变化。"
        composer.send_keys(text)
        submit = wait.until(
            lambda current: _find_first(
                current,
                (
                    '[data-testid="tweetButtonInline"]',
                    '[data-testid="tweetButton"]',
                    'button[data-testid*="tweetButton"]',
                ),
            )
        )
        if submit is None:
            return False, "未找到回复提交按钮，未提交内容。"
        if submit.get_attribute("aria-disabled") == "true" or not submit.is_enabled():
            return False, "X 未启用回复提交按钮，未提交内容。"
        _click_via_cdp(driver, submit)
    except Exception as exc:
        return False, f"回复编辑或提交步骤失败：{str(exc)[:240]}"

    def confirmed(current: Any) -> bool:
        try:
            toast = current.find_elements(By.CSS_SELECTOR, '[data-testid="toast"]')
            if any(re.search(r"sent|posted|已发送|已发布", item.text, re.IGNORECASE) for item in toast):
                return True
            normalized = re.sub(r"\s+", " ", text).strip()
            return bool(current.execute_script(
                "const target=arguments[0]; const id=arguments[1]; "
                "return [...document.querySelectorAll('article[data-testid=\"tweet\"]')].some(a => { "
                "const body=(a.querySelector('[data-testid=\"tweetText\"]')?.innerText||'').replace(/\\s+/g,' ').trim(); "
                "const links=a.querySelectorAll('a[href*=\"/status/\"]'); "
                "const isSource=[...links].some(x=>x.href.includes('/status/'+id)); "
                "return !isSource && body===target; });",
                normalized,
                target_id,
            ))
        except Exception:
            return False

    try:
        wait.until(confirmed)
        return True, "X 已确认回复提交。"
    except Exception:
        return False, "提交状态无法确认；为避免重复回复，没有自动再次提交。"


def publish_replies(
    *,
    drafts: list[dict[str, Any]],
    accounts: dict[str, dict[str, Any]],
    cancel_file: Path,
    event_root: Path,
) -> dict[str, Any]:
    from selenium.common.exceptions import WebDriverException

    published: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    total = len(drafts)
    _write_event(event_root, {"event": "publish_attempt", "total": total})
    for account_id, account in accounts.items():
        account_drafts = [item for item in drafts if str(item.get("account_id") or "") == account_id]
        if not account_drafts:
            continue
        try:
            driver = open_selenium_profile(
                str(account.get("profile_id") or ""),
                known_endpoint=str(account.get("cdp_endpoint") or ""),
            )
        except BrowserSessionError as exc:
            failures.extend({"draft": item, "error": str(exc), "error_code": exc.code} for item in account_drafts)
            continue
        try:
            for draft in account_drafts:
                if cancel_file.is_file():
                    return {
                        "success": False,
                        "error_code": "TASK_CANCELLED",
                        "message": "任务已取消；已确认的回复已保留，未完成的草案不会自动重试。",
                        "published": published,
                        "failed": failures,
                        "posted": len(published),
                        "total": total,
                    }
                try:
                    ok, message = _publish_one(driver, draft)
                except WebDriverException as exc:
                    ok, message = False, f"浏览器执行异常：{str(exc)[:240]}"
                event = {
                    "event": "publish_result",
                    "tweet_id": str(draft.get("target_post_id") or draft.get("id") or ""),
                    "ok": ok,
                    "draft": draft,
                    "message": message,
                    "total": total,
                }
                _write_event(event_root, event, account_id=account_id)
                if ok:
                    published.append({"account_id": account_id, "target_post_id": event["tweet_id"]})
                else:
                    failures.append({"account_id": account_id, "draft": draft, "error": message})
                time.sleep(1.0)
        finally:
            driver.quit()
    first_failure = failures[0] if failures else {}
    return {
        "success": bool(total) and len(published) == total,
        "error_code": None if len(published) == total else "RESULT_UNCONFIRMED" if not failures else "PARTIAL_SUCCESS",
        "message": str(first_failure.get("error") or "")[:500] or None,
        "published": published,
        "failed": failures,
        "posted": len(published),
        "total": total,
    }


def _write_event(root: Path, event: dict[str, Any], *, account_id: str = "") -> None:
    if account_id:
        state_dir = root / "runtime" / account_id / "state"
    else:
        state_dir = root / "runtime" / "system" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    event_path = state_dir / "runner_events.jsonl"
    with event_path.open("a", encoding="utf-8") as handle:
        record = {**event}
        record.setdefault("ts", datetime.now(UTC).isoformat())
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
