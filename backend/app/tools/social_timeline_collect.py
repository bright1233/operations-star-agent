"""Web-owned, read-only X timeline collector using a BitBrowser CDP profile."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

SCRIPT = r'''(() => {
  const numeric = (value) => { const text = String(value || '').replace(/,/g, '').trim(); const match = text.match(/([\d.]+)\s*([KMB])?/i); if (!match) return null; const factor = { K: 1e3, M: 1e6, B: 1e9 }[(match[2] || '').toUpperCase()] || 1; return Math.round(Number(match[1]) * factor); };
  const textOf = (node) => node ? (node.innerText || node.textContent || '').trim() : '';
  const metric = (article, name) => { const button = article.querySelector(`[data-testid="${name}"]`); return numeric(button && (button.getAttribute('aria-label') || textOf(button))); };
  const records = () => [...document.querySelectorAll('article[data-testid="tweet"]')].map((article) => { const statusUrls = [...article.querySelectorAll('a[href*="/status/"]')].map((link) => link.href).filter((href) => /\/status\/\d+/.test(href)); const time = article.querySelector('time'); const status = time?.closest('a[href*="/status/"]')?.href || statusUrls[0]; const id = (status || '').match(/\/status\/(\d+)/)?.[1]; const userLink = [...article.querySelectorAll('a[href^="/"]')].map((link) => ({ href: link.href, text: textOf(link) })).find((link) => /^https:\/\/x\.com\/[^/]+$/.test(link.href)); const handle = userLink ? new URL(userLink.href).pathname.slice(1) : ''; const articleText = textOf(article); const isReply = /replying to|回复给|回覆\s*@/i.test(articleText); const parentTweetUrl = isReply ? statusUrls.find((href) => href !== status) || '' : ''; const views = metric(article, 'app-text-transition-container') || numeric(textOf(article.querySelector('[aria-label*="views" i]'))); return { tweetId: id || '', text: textOf(article.querySelector('[data-testid="tweetText"]')), url: status || '', publishedAt: time ? time.dateTime : '', authorHandle: handle, authorName: userLink ? userLink.text.replace(/@\S+/, '').trim() : '', likeCount: metric(article, 'like') ?? 0, replyCount: metric(article, 'reply') ?? 0, repostCount: metric(article, 'retweet') ?? 0, viewCount: views, parentTweetUrl, postKind: isReply && parentTweetUrl ? 'reply' : isReply ? 'unclassified' : 'post' }; }).filter((item) => item.tweetId);
  window.__xSocialAnalysis = { records };
})();'''


def _driver_path() -> Path:
    configured = os.environ.get("WEB_ANALYTICS_CHROMEDRIVER", "").strip()
    if configured and Path(configured).is_file():
        return Path(configured)
    candidate = Path(os.environ.get("APPDATA", "")) / "BitBrowser" / "chromedriver" / "148" / "chromedriver.exe"
    if candidate.is_file():
        return candidate
    raise RuntimeError("BitBrowser ChromeDriver is not available")


def collect_timeline(*, api_url: str, profile_id: str, handle: str, kind: str, max_scrolls: int, max_records: int) -> dict[str, Any]:
    if kind not in {"main_post", "reply"}:
        return {"success": False, "error": "Unsupported collection kind"}
    endpoint = f"{api_url.rstrip('/')}/browser/open"
    response = httpx.post(endpoint, json={"id": profile_id, "queue": True}, timeout=60)
    payload = response.json()
    address = str((payload.get("data") or {}).get("http") or "").strip()
    if not payload.get("success") or not address:
        raise RuntimeError("BitBrowser did not return a CDP address")
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service

    options = Options()
    options.add_experimental_option("debuggerAddress", address.removeprefix("http://").removeprefix("https://"))
    driver = webdriver.Chrome(service=Service(str(_driver_path())), options=options)
    try:
        suffix = "/with_replies" if kind == "reply" else ""
        driver.switch_to.new_window("tab")
        driver.get(f"https://x.com/{quote(handle.strip().lstrip('@'))}{suffix}")
        time.sleep(3)
        driver.execute_cdp_cmd("Runtime.evaluate", {"expression": SCRIPT, "returnByValue": True})
        records: dict[str, dict[str, Any]] = {}
        stagnant = 0
        for scroll in range(max_scrolls):
            result = driver.execute_cdp_cmd("Runtime.evaluate", {"expression": "window.__xSocialAnalysis.records()", "returnByValue": True})
            values = ((result.get("result") or {}).get("value") or [])
            before = len(records)
            for item in values:
                if not isinstance(item, dict) or item.get("postKind") != ("post" if kind == "main_post" else "reply"):
                    continue
                if str(item.get("authorHandle", "")).strip().lstrip("@").lower() != handle.strip().lstrip("@").lower():
                    continue
                records[str(item["tweetId"])] = item
            if len(records) >= max_records:
                break
            driver.execute_script("window.scrollBy(0, Math.max(700, window.innerHeight * 0.85));")
            time.sleep(1.2)
            stagnant = stagnant + 1 if len(records) == before else 0
            if stagnant >= 4:
                break
        return {"success": True, "records": list(records.values()), "scroll_count": scroll + 1 if max_scrolls else 0}
    finally:
        driver.quit()
