"""Generate standalone X copy using task-scoped Web model settings."""

from __future__ import annotations

import json
import os
import re
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import requests

from app.json_store import read_json

ROOT = Path(__file__).resolve().parents[1]
URL_PATTERN = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
HASHTAG_PATTERN = re.compile(r"(?:^|\s)#\w+", re.UNICODE)
BLOCKED_PATTERN = re.compile(r"\b(?:follow|dm|direct message|link in bio|subscribe|onlyfans|buy now)\b", re.IGNORECASE)
MAX_COPY_LENGTH = 140
MIN_COPY_LENGTH = 40


class CopyGenerationError(RuntimeError):
    pass


def _settings() -> dict[str, Any]:
    settings = read_json(ROOT / "config" / "settings.json", {})
    if str(settings.get("copyMode", "ai")).lower() != "ai":
        raise CopyGenerationError("AI copy generation is disabled in settings.json")
    config = {
        "apiBaseUrl": os.environ.get("X_AUTO_POST_MODEL_BASE_URL", "").strip(),
        "apiKey": os.environ.get("X_AUTO_POST_MODEL_API_KEY", "").strip(),
        "tweetCopyModel": os.environ.get("X_AUTO_POST_MODEL_NAME", "").strip(),
        "maxTokens": os.environ.get("X_AUTO_POST_MODEL_MAX_TOKENS", "800"),
    }
    required = ("apiBaseUrl", "apiKey", "tweetCopyModel")
    missing = [name for name in required if not str(config.get(name, "")).strip()]
    if missing:
        raise CopyGenerationError(f"Copy model configuration is missing: {', '.join(missing)}")
    return {
        "apiBaseUrl": str(config["apiBaseUrl"]).rstrip("/"),
        "apiKey": str(config["apiKey"]),
        "model": str(config["tweetCopyModel"]),
        "maxTokens": min(1000, int(config.get("maxTokens", 800))),
    }


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _safe_candidate(value: Any, history: list[str], accepted: list[str]) -> str | None:
    text = _normalize(str(value or ""))
    if len(text) < MIN_COPY_LENGTH or len(text) > MAX_COPY_LENGTH:
        return None
    if URL_PATTERN.search(text) or HASHTAG_PATTERN.search(text) or BLOCKED_PATTERN.search(text):
        return None
    comparison = [_normalize(item).lower() for item in history + accepted if _normalize(item)]
    if any(text.lower() == item or SequenceMatcher(None, text.lower(), item).ratio() >= 0.82 for item in comparison):
        return None
    return text


def _fallback_candidate(material: dict[str, Any], history: list[str]) -> str:
    """Keep a post task usable when an otherwise available model emits malformed JSON."""
    source = _normalize(str(material.get("description") or material.get("caption") or material.get("promptSummary") or ""))
    source = URL_PATTERN.sub("", source).replace("#", "")
    source = re.sub(r"[\r\n]+", " ", source).strip(" .!?")
    if source:
        candidate = f"A little moment from today: {source}"
    else:
        candidate = "A little moment from today, simple, real, and worth remembering."
    candidate = _normalize(candidate)
    if len(candidate) > MAX_COPY_LENGTH:
        candidate = candidate[:MAX_COPY_LENGTH].rsplit(" ", 1)[0].rstrip(".,;:!? ") + "."
    if len(candidate) < MIN_COPY_LENGTH or _safe_candidate(candidate, history, []) is None:
        candidate = "A little moment from today, simple, real, and worth remembering."
    return candidate


def _prompt(role: dict[str, Any], material: dict[str, Any], history: list[str]) -> tuple[str, str]:
    persona = _normalize(str(role.get("persona", "")))
    if not persona:
        raise CopyGenerationError(f"role {role.get('roleId')} has no persona")
    system = """Write standalone X posts in natural American English. Return JSON only.
The post must match the supplied role persona and material context. Write 40 to 140
characters: short, casual, specific where context permits, and human. Do not use hashtags, links,
follow/DM requests, sales language, insults, explicit sexual language, unsupported
claims, markdown, or generic AI assistant wording."""
    user = f"""Role: {role.get('roleName', '')}
Persona: {persona}
Region: {role.get('region', '')}
Language: {role.get('language', 'en')}
Material type: {material.get('type', '')}
Material filename: {material.get('name', '')}
Material description: {material.get('description') or material.get('promptSummary') or 'No additional description is available.'}
Recent published copy (do not copy or closely paraphrase): {json.dumps(history[-12:], ensure_ascii=False)}

Generate exactly three distinct candidates. Return only:
{{"candidates":["candidate one","candidate two","candidate three"]}}"""
    return system, user


def generate_copy(role: dict[str, Any], material: dict[str, Any], history: list[str]) -> str:
    config = _settings()
    system, user = _prompt(role, material, history)
    payload = {
        "model": config["model"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "max_tokens": config["maxTokens"],
        "temperature": 0.7,
    }
    if "dashscope.aliyuncs.com" in config["apiBaseUrl"]:
        payload["enable_thinking"] = False
    content = ""
    last_error = ""
    for attempt in range(1, 4):
        try:
            response = requests.post(
                f"{config['apiBaseUrl']}/chat/completions",
                headers={"Authorization": f"Bearer {config['apiKey']}", "Content-Type": "application/json"},
                json=payload,
                timeout=60,
            )
            if response.status_code == 200:
                content = str(response.json()["choices"][0]["message"]["content"] or "")
                if content.strip():
                    break
                last_error = "model returned empty content"
            else:
                last_error = f"copy API HTTP {response.status_code}"
        except (requests.RequestException, KeyError, TypeError, ValueError) as error:
            last_error = str(error)
        if attempt < 3:
            time.sleep(attempt * 2)
    if not content.strip():
        raise CopyGenerationError(f"copy generation failed: {last_error}")
    try:
        parsed = json.loads(content.strip().removeprefix("```json").removesuffix("```").strip())
        raw_candidates = parsed.get("candidates", [])
    except (json.JSONDecodeError, AttributeError):
        # Ask once more with the invalid response in context. Some providers
        # occasionally truncate the first JSON response despite the prompt.
        correction = {
            **payload,
            "messages": [
                *payload["messages"],
                {"role": "assistant", "content": content},
                {"role": "user", "content": "Return valid JSON only, with a candidates array of three complete short posts."},
            ],
        }
        try:
            response = requests.post(
                f"{config['apiBaseUrl']}/chat/completions",
                headers={"Authorization": f"Bearer {config['apiKey']}", "Content-Type": "application/json"},
                json=correction,
                timeout=60,
            )
            corrected = str(response.json()["choices"][0]["message"]["content"] or "") if response.status_code == 200 else ""
            parsed = json.loads(corrected.strip().removeprefix("```json").removesuffix("```").strip())
            raw_candidates = parsed.get("candidates", [])
        except (requests.RequestException, KeyError, TypeError, ValueError, json.JSONDecodeError, AttributeError):
            raw_candidates = []
    accepted: list[str] = []
    for candidate in raw_candidates if isinstance(raw_candidates, list) else []:
        safe = _safe_candidate(candidate, history, accepted)
        if safe:
            accepted.append(safe)
    return accepted[0] if accepted else _fallback_candidate(material, history)
