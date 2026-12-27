"""Qwen-backed post copy generation with deterministic local validation."""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

import httpx

from app.core.config import settings


class QwenError(RuntimeError):
    pass


URL_PATTERN = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
HASHTAG_PATTERN = re.compile(r"(?:^|\s)#\w+", re.UNICODE)
BLOCKED_PATTERN = re.compile(r"\b(?:follow|dm|direct message|link in bio|subscribe|onlyfans|buy now)\b", re.IGNORECASE)


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _valid(value: object, history: list[str], accepted: list[str]) -> str | None:
    text = _clean(str(value or ""))
    if not 40 <= len(text) <= 140 or URL_PATTERN.search(text) or HASHTAG_PATTERN.search(text) or BLOCKED_PATTERN.search(text):
        return None
    prior = [_clean(item).lower() for item in [*history, *accepted] if _clean(item)]
    if any(text.lower() == item or SequenceMatcher(None, text.lower(), item).ratio() >= 0.82 for item in prior):
        return None
    return text


async def generate_post_copy(*, role_name: str, persona: str, language: str, description: str, prompt_summary: str, history: list[str]) -> str:
    api_key = settings.llm_api_key.get_secret_value()
    if not api_key or not settings.llm_base_url or not settings.llm_model:
        raise QwenError("Qwen API 尚未配置。")
    if not persona.strip():
        raise QwenError("角色缺少人设，无法生成发帖文案。")
    system = "Return JSON only. Write natural X posts matching the supplied persona. Never use hashtags, URLs, calls to follow or DM, sales language, unsupported claims, markdown, or explicit sexual language."
    prompt = {
        "role": role_name,
        "persona": persona,
        "language": language or "en",
        "material_description": description or prompt_summary or "No material description is available.",
        "recent_posts": history[-12:],
        "requirements": "Generate exactly three distinct candidates, each 40-140 characters. Return {\"candidates\":[...]}",
    }
    try:
        async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
            response = await client.post(
                f"{settings.llm_base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": settings.llm_model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}], "temperature": 0.7, "max_tokens": min(settings.llm_max_tokens, 1000)},
            )
        response.raise_for_status()
        content = str(response.json()["choices"][0]["message"]["content"])
        data = json.loads(content.removeprefix("```json").removesuffix("```").strip())
    except (httpx.HTTPError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise QwenError("Qwen 文案生成失败。") from exc
    accepted: list[str] = []
    for candidate in data.get("candidates", []) if isinstance(data, dict) else []:
        safe = _valid(candidate, history, accepted)
        if safe:
            accepted.append(safe)
    if not accepted:
        raise QwenError("Qwen 未生成符合规则的文案。")
    return accepted[0]
