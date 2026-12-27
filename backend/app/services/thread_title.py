"""Generate concise, readable titles for agent conversations."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import settings

TITLE_MAX_LENGTH = 24
_ROLE_PATTERN = re.compile(r"\b([A-Z][A-Za-z0-9]*(?:[ _-][A-Z][A-Za-z0-9]*){0,3})\b")


@dataclass(frozen=True)
class ThreadTitle:
    title: str
    source: str


def _clean_title(value: str) -> str:
    value = re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()
    value = re.sub(r"^(?:title|标题)\s*[:：]\s*", "", value, flags=re.IGNORECASE)
    value = value.strip("\"'“”‘’「」『』")
    value = re.sub(r"[。！？!?，,；;：:]+$", "", value).strip()
    return value[:TITLE_MAX_LENGTH].rstrip()


def _role_name(message: str) -> str:
    ignored = {
        "Analyze",
        "Current",
        "Please",
        "Recent",
        "Show",
        "Tessa",
        "Morgan",
        "What",
        "Which",
    }
    for match in _ROLE_PATTERN.finditer(message):
        candidate = match.group(1).strip()
        if candidate not in ignored and len(candidate) >= 3:
            return candidate
    if "Tessa Morgan" in message:
        return "Tessa Morgan"
    return ""


def local_thread_title(message: str) -> str:
    """Return an immediate deterministic title while the model is unavailable."""
    text = re.sub(r"\s+", " ", str(message or "")).strip()
    compact = text.lower()
    role = _role_name(text)

    if re.search(r"你好|您好|hello|hi\b|hey\b|在吗|早上好|晚上好", compact, re.IGNORECASE):
        return "日常问候"
    if "竞品" in text or "竞争对手" in text:
        return "竞品表现对比"
    if any(word in text for word in ("素材", "视频素材", "图片素材")):
        return f"{role}素材查询" if role else "视频素材查询"
    if any(word in text for word in ("发帖", "发布", "帖子")) and any(
        word in text for word in ("失败", "报错", "原因", "异常")
    ):
        return "自动发帖失败排查"
    if any(word in text for word in ("数据", "趋势", "互动", "指标", "统计", "分析")):
        if re.search(r"30\s*天|三十天", text):
            return "近30天互动趋势分析"
        return "近期互动数据分析"
    if any(word in text for word in ("功能", "能做什么", "怎么用", "如何使用")):
        return "智能体功能介绍"
    if any(word in text for word in ("任务", "执行", "运行", "状态", "暂停", "删除")):
        return f"{role}任务查询" if role else "任务状态查询"
    if any(word in text for word in ("建议", "优化", "运营")):
        return "运营策略建议"

    fallback = _clean_title(re.sub(r"[。！？!?]+$", "", text))
    return fallback if len(fallback) >= 2 else "运营问题咨询"


def _content_from_response(payload: dict[str, Any]) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message", {})
    content = message.get("content", "") if isinstance(message, dict) else ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
    return ""


def _model_title(content: str) -> str:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            return ""
        try:
            payload = json.loads(match.group(0))
        except json.JSONDecodeError:
            return ""
    if not isinstance(payload, dict):
        return ""
    return _clean_title(str(payload.get("title", "")))


async def generate_thread_title(message: str) -> ThreadTitle:
    """Refine the local title with Qwen and fall back without blocking creation."""
    fallback = local_thread_title(message)
    api_key = settings.llm_api_key.get_secret_value()
    model = settings.agent_router_model or settings.llm_model
    if not api_key or not settings.llm_base_url or not model:
        return ThreadTitle(fallback, "local")

    request: dict[str, Any] = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 40,
        "messages": [
            {
                "role": "system",
                "content": (
                    "为运营智能体会话生成简短标题。只返回 JSON，格式为 "
                    '{"title":"..."}。标题使用中文，概括用户首个问题，长度 2 到 24 个字符，'
                    "不要加引号、序号、句号或解释。"
                ),
            },
            {"role": "user", "content": message},
        ],
    }
    if settings.llm_enable_structured_output:
        request["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    timeout = min(max(settings.llm_timeout_seconds, 2), 8)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{settings.llm_base_url.rstrip('/')}/chat/completions",
                headers=headers,
                json=request,
            )
        response.raise_for_status()
        title = _model_title(_content_from_response(response.json()))
        if 2 <= len(title) <= TITLE_MAX_LENGTH:
            return ThreadTitle(title, "model")
    except (httpx.HTTPError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        pass
    return ThreadTitle(fallback, "local")
