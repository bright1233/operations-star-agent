"""Read-only multi-agent graph for the operational assistant.

The existing ``agent_graph`` remains the compatibility path for task planning.
This graph is deliberately separate so chat queries cannot reach write tools.
"""

import asyncio
import json
import logging
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

import httpx
from langgraph.graph import END, START, StateGraph
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent.contracts import AgentHandoff, normalize_agent_result
from app.agent.specialists import specialist_runnable
from app.core.config import settings
from app.core.metrics import AGENT_HANDOFFS, AGENT_NODE_LATENCY
from app.core.permissions import accessible_account_ids, has_full_account_scope
from app.db import SessionLocal
from app.models import (
    AnalysisItem,
    AnalysisRun,
    BrowserProfile,
    ContentItem,
    ManagedRole,
    RoleMediaAsset,
    Task,
    TaskTemplate,
    User,
    XAccount,
)
from app.services.model_health import model_health
from app.services.operation_metrics import build_operation_metrics
from app.tools.adapters import execute_registered_tool
from app.tools.base import ToolContext

READONLY_TOOLS: dict[str, tuple[str, ...]] = {
    # Keep this declaration aligned with Tool Registry names.  Some older
    # names (x.metrics.read, system.health, ...) were never registered and
    # made capability inspection misleading even though the handlers query
    # the same data directly.
    "data": ("x.account.read", "x.main_post.analyze", "x.reply.analyze", "x.engagement.analyze"),
    "status": ("x.account.read",),
    "analysis": (
        "x.competitor.analyze",
        "x.main_post.analyze",
        "x.reply.analyze",
        "x.engagement.analyze",
    ),
    "content": (),
    "data_content": (
        "x.account.read",
        "x.post.generate",
        "media.image.analyze",
        "x.competitor.analyze",
        "x.main_post.analyze",
        "x.reply.analyze",
        "x.engagement.analyze",
    ),
}

READONLY_ROUTER_TIMEOUT_SECONDS = 8.0
READONLY_MODEL_TIMEOUT_SECONDS = 12.0


def _readonly_model_timeout(maximum: float) -> float:
    """Keep interactive agent calls bounded even when the global timeout is larger."""
    try:
        configured = float(settings.llm_timeout_seconds)
    except (TypeError, ValueError):
        configured = maximum
    return max(1.0, min(configured, maximum))


def _model_request_body(payload: dict[str, Any]) -> dict[str, Any]:
    """Disable unnecessary hidden reasoning for fact-based Qwen requests."""
    if settings.llm_provider.lower() == "qwen" or "dashscope.aliyuncs.com" in settings.llm_base_url:
        return {**payload, "enable_thinking": False}
    return payload


ANSWER_MAX_CHARS = 360
CHAT_ANSWER_MAX_CHARS = 280
logger = logging.getLogger(__name__)


class ReadonlyAgentState(TypedDict, total=False):
    user_input: str
    user_id: str
    account_ids: list[str]
    start_date: str | None
    end_date: str | None
    session: AsyncSession
    user: User
    intent: str
    specialist: str
    result: dict[str, Any]
    errors: list[dict[str, str]]
    mode: str
    stream_queue: Any
    conversation_context: dict[str, Any]
    recent_messages: list[dict[str, str]]
    account_memories: list[dict[str, Any]]
    selected_agents: list[str]
    capabilities: list[str]
    capability_tools: list[str]
    communication_mode: str
    legacy_handoff_trace: bool
    flow: str
    current_phase: str
    shared_state_version: str
    route_trace: list[dict[str, Any]]
    supervisor_decision: dict[str, Any]
    collaborative_artifacts: dict[str, dict[str, Any]]
    handoffs: list[dict[str, Any]]


def classify_readonly_intent(text: str) -> tuple[str, str]:
    lowered = text.lower()
    analysis_words = (
        "分析",
        "竞品",
        "主贴",
        "回复分析",
        "互动分析",
        "趋势",
        "对比",
        "analy",
        "performance",
    )
    status_words = (
        "状态",
        "健康",
        "运行",
        "在线",
        "登录",
        "浏览器",
        "bitbrowser",
        "redis",
        "worker",
        "服务",
        "status",
        "health",
    )
    content_words = ("素材", "视频", "图片", "文案", "内容与素材", "media", "asset", "copy")
    data_words = ("查数据", "查询数据", "数据", "指标", "统计", "多少", "总览", "metrics", "data")
    if any(word in lowered for word in analysis_words):
        return "analysis", "Analysis Agent"
    if any(word in lowered for word in status_words):
        return "status", "Status Agent"
    if any(word in lowered for word in content_words):
        return "content", "Content Agent"
    if any(word in lowered for word in data_words):
        return "data", "Data Agent"
    return "unknown", "Supervisor Agent"


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    return any(term in text for term in terms)


def _is_analysis_question(text: str) -> bool:
    lowered = text.lower()
    return _contains_any(
        lowered,
        (
            "分析",
            "趋势",
            "对比",
            "表现",
            "转化",
            "原因分析",
            "竞品",
            "主帖分析",
            "回复分析",
            "互动分析",
            "analysis",
            "trend",
            "compare",
            "performance",
        ),
    )


def _is_content_question(text: str) -> bool:
    return _contains_any(
        text.lower(),
        (
            "素材",
            "视频素材",
            "图片素材",
            "素材描述",
            "内容与素材",
            "可用视频",
            "文案",
            "media",
            "asset",
            "copy",
        ),
    )


def _is_content_analysis_question(text: str) -> bool:
    """Identify questions that need both content/materials and performance data."""
    lowered = text.lower()
    return _is_content_question(lowered) and _contains_any(
        lowered,
        (
            "互动",
            "效果",
            "表现",
            "最好",
            "排名",
            "对比",
            "趋势",
            "原因",
            "关联",
            "performance",
            "engagement",
        ),
    )


def _canonical_mode_for_intent(intent: str) -> str:
    return {
        "chat": "chat",
        "status": "task_environment",
        "data": "data_content_analysis",
        "analysis": "data_content_analysis",
        "content": "data_content_analysis",
        "data_content": "data_content_analysis",
        "advice": "operations_advice",
        "write": "task_environment",
    }.get(intent, "chat")


def _canonical_specialist_for_intent(intent: str) -> str:
    return {
        "chat": "Conversation Agent",
        "status": "Task & Environment Agent",
        "data": "Data & Content Analysis Agent",
        "analysis": "Data & Content Analysis Agent",
        "content": "Data & Content Analysis Agent",
        "data_content": "Data & Content Analysis Agent",
        "advice": "Operations Advice Agent",
        "write": "Task & Environment Agent",
    }.get(intent, "Supervisor Agent")


def _normalize_mode(mode: str) -> str:
    return {
        "task_status": "task_environment",
        "data_analysis": "data_content_analysis",
        "content": "data_content_analysis",
    }.get(mode, mode)


def _route_data_content_question(question: str, intent: str) -> str:
    if _is_content_analysis_question(question):
        return "data_content"
    return intent


def _is_write_request(text: str) -> bool:
    lowered = re.sub(r"\s+", "", text.lower())
    write_terms = (
        "创建",
        "新建",
        "删除",
        "保存",
        "修改",
        "编辑",
        "暂停任务",
        "启动任务",
        "恢复任务",
        "发布帖子",
        "发布推文",
        "执行任务",
        "运行任务",
        "create task",
        "delete task",
        "pause task",
        "start task",
        "publish post",
    )
    return _contains_any(lowered, write_terms)


def classify_auto_intent(text: str) -> tuple[str, str] | None:
    """Resolve high-confidence routes locally and leave ambiguous prompts to Qwen."""
    lowered = re.sub(r"\s+", "", text.lower())
    if not lowered:
        return "chat", "Conversation Agent"

    if _is_write_request(lowered):
        return "write", "Task Action Guide"

    advice_terms = (
        "建议",
        "优化",
        "策略",
        "怎么做",
        "如何做",
        "应该怎么",
        "运营方案",
        "提升",
        "改进",
        "制定",
        "优先级",
        "下一步",
        "计划",
        "安排",
        "方向",
        "recommend",
        "recommendation",
        "advice",
        "strategy",
        "optimize",
    )
    status_terms = (
        "任务",
        "失败",
        "报错",
        "异常",
        "执行情况",
        "执行进度",
        "进度",
        "状态",
        "运行",
        "排队",
        "暂停",
        "浏览器",
        "环境",
        "绑定",
        "redis",
        "worker",
        "服务",
        "在线",
        "登录",
        "整体",
        "现状",
        "现在怎么样",
        "task",
        "tasks",
        "browser",
        "profile",
        "status",
        "health",
        "failed",
        "running",
    )
    content_terms = (
        "素材",
        "视频素材",
        "图片素材",
        "素材描述",
        "内容与素材",
        "可用视频",
        "文案",
        "media",
        "asset",
        "copy",
    )
    data_terms = (
        "数据",
        "指标",
        "统计",
        "多少",
        "数量",
        "总量",
        "查看量",
        "点赞",
        "回复数",
        "发帖数",
        "近7天",
        "最近7天",
        "metrics",
        "data",
        "count",
    )
    chat_terms = (
        "你好",
        "您好",
        "嗨",
        "谢谢",
        "你是谁",
        "你能做什么",
        "你有哪些功能",
        "有什么功能",
        "介绍一下",
        "hello",
        "hi",
        "thanks",
        "what can you do",
    )

    if _contains_any(lowered, advice_terms):
        return "advice", "Operations Advice Agent"
    if _contains_any(lowered, status_terms):
        return "status", "Task Status Agent"
    if _is_analysis_question(lowered):
        return "analysis", "Data Analysis Agent"
    if _contains_any(lowered, content_terms):
        return "content", "Content Agent"
    if _contains_any(lowered, data_terms):
        return "data", "Data Analysis Agent"
    if len(lowered) <= 20 and _contains_any(lowered, chat_terms):
        return "chat", "Conversation Agent"
    return None


def _date_range(text: str, start_value: str | None, end_value: str | None) -> tuple[str, str]:
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    lowered = text.lower()
    if not start_value and not end_value:
        explicit = re.search(
            r"(?P<start>\d{4}-\d{2}-\d{2})\s*(?:到|至|to|~|\-|至)\s*(?P<end>\d{4}-\d{2}-\d{2})",
            text,
            flags=re.IGNORECASE,
        )
        if explicit:
            start_value = explicit.group("start")
            end_value = explicit.group("end")
    if start_value or end_value:
        end = date.fromisoformat(end_value) if end_value else today
        start = date.fromisoformat(start_value) if start_value else end
        if end < start:
            raise ValueError("日期范围无效：开始日期晚于结束日期")
        if (end - start).days > 366:
            raise ValueError("日期范围不能超过366天")
        return start.isoformat(), end.isoformat()
    if re.search(r"昨天|yesterday", lowered):
        target = today - timedelta(days=1)
        return target.isoformat(), target.isoformat()
    if re.search(r"今天|today", lowered):
        return today.isoformat(), today.isoformat()
    if re.search(r"本周|this\s+week", lowered):
        start = today - timedelta(days=today.weekday())
        return start.isoformat(), today.isoformat()
    end = today
    match = re.search(r"(?:最近|近|last)\s*(\d+)\s*(?:天|days?)", text.lower())
    days = max(1, min(int(match.group(1)), 366)) if match else 7
    start = end - timedelta(days=days - 1)
    if end < start or (end - start).days > 366:
        return (end - timedelta(days=6)).isoformat(), end.isoformat()
    return start.isoformat(), end.isoformat()


def _is_future_query(text: str) -> bool:
    lowered = re.sub(r"\s+", "", text.lower())
    return bool(re.search(r"未来\d*天|下周|下个月|future\s+\d*\s*days?", lowered))


def _has_explicit_date_range(text: str) -> bool:
    return bool(
        re.search(
            r"\d{4}-\d{2}-\d{2}\s*(?:到|至|to|~|-)\s*\d{4}-\d{2}-\d{2}",
            text,
            flags=re.IGNORECASE,
        )
    )


def _date_error_result(message: str, *, source: str = "query_parser") -> dict[str, Any]:
    return {
        "answer": message,
        "cards": [],
        "table": [],
        "chart": {"type": "query_error"},
        "warnings": [message],
        "sources": [source],
        "query_error": True,
    }


async def _scope(state: ReadonlyAgentState) -> set[str]:
    requested = {str(item).strip() for item in state.get("account_ids", []) if str(item).strip()}
    allowed = await accessible_account_ids(state["session"], state["user"])
    return requested & allowed if requested else allowed


def _normalize_role_reference(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _role_value_in_question(question: str, value: str) -> bool:
    normalized_value = _normalize_role_reference(value)
    if not normalized_value:
        return False
    parts = [part for part in re.split(r"\s+", str(value).strip()) if part]
    pattern = r"\s*".join(re.escape(part) for part in parts)
    for match in re.finditer(pattern, question, flags=re.IGNORECASE):
        ascii_reference = all(
            char.isascii() and (char.isalnum() or char in "_-") for char in normalized_value
        )
        if ascii_reference and any(char.isalpha() for char in normalized_value):
            before_index = match.start() - 1
            while before_index >= 0 and question[before_index].isspace():
                before_index -= 1
            after_index = match.end()
            while after_index < len(question) and question[after_index].isspace():
                after_index += 1
            before = question[before_index] if before_index >= 0 else ""
            after = question[after_index] if after_index < len(question) else ""
        else:
            before = question[match.start() - 1] if match.start() else ""
            after = question[match.end()] if match.end() < len(question) else ""
        adjacent_ascii = any(
            bool(char) and char.isascii() and (char.isalnum() or char in "_-")
            for char in (before, after)
        )
        if not ascii_reference or not adjacent_ascii:
            return True
    return False


def _role_query_hint(question: str) -> str:
    patterns = (
        r"(?P<role>.+?)\s*(?:现在|当前|目前|今天|昨天|本周|最近|近\s*\d+\s*天)\s*(?:\d+\s*天\s*)?(?:有(?:哪些|多少)?|的|执行了?)?\s*(?:可用|未使用|已使用)?\s*(?:自动发帖|自动回复|自动浏览互动|发帖|回复|浏览互动)?\s*(?:任务|执行情况|任务状态|数据|指标|素材|视频素材|图片素材|文案|内容|浏览器|环境)",
        r"(?P<role>.+?)\s*(?:有(?:哪些|多少)?|的)\s*(?:现在|当前|目前|今天|昨天|本周|最近|近\s*\d+\s*天)?\s*(?:可用|未使用|已使用)?\s*(?:自动发帖|自动回复|自动浏览互动|发帖|回复|浏览互动)?\s*(?:任务|执行情况|任务状态|数据|指标|素材|视频素材|图片素材|文案|内容|浏览器|环境)",
        r"(?:role|account)\s+(?P<role>[A-Za-z0-9_-]+)\s*(?:tasks?|status)?",
    )
    noise_prefix = re.compile(r"^(?:查询|查看|列出|统计|请问|请|帮我|告诉我)\s*", re.IGNORECASE)
    generic = {
        "当前",
        "目前",
        "现在",
        "今天",
        "昨天",
        "本周",
        "最近",
        "所有",
        "任务",
        "执行情况",
        "任务状态",
        "数据",
        "指标",
        "素材",
        "视频素材",
        "图片素材",
        "文案",
        "内容",
        "有哪些",
        "多少",
    }
    for pattern in patterns:
        match = re.search(pattern, question, flags=re.IGNORECASE)
        if not match:
            continue
        candidate = noise_prefix.sub("", match.group("role")).strip(" \t，,。？！?!：:")
        candidate = re.sub(
            r"(?:当前|目前|现在|今天|昨天|本周|最近|所有|有哪些|多少|任务|执行情况|任务状态|的)\s*$",
            "",
            candidate,
        ).strip()
        if candidate and candidate not in generic and len(_normalize_role_reference(candidate)) > 1:
            return candidate
    return ""


def _is_context_followup(question: str) -> bool:
    lowered = re.sub(r"\s+", "", question.lower())
    return _contains_any(
        lowered,
        (
            "那",
            "它",
            "该角色",
            "这个",
            "昨天",
            "今天",
            "本周",
            "最近",
            "为什么",
            "原因",
            "呢",
            "继续",
            "再",
            "建议",
            "优化",
            "具体",
            "给出",
        ),
    )


def _asks_all_accounts(question: str) -> bool:
    lowered = re.sub(r"\s+", "", question.lower())
    return _contains_any(lowered, ("所有账号", "全部账号", "各账号", "allaccounts"))


async def _resolve_role_filter(
    state: ReadonlyAgentState, account_ids: set[str]
) -> tuple[ManagedRole | None, str, list[ManagedRole]]:
    roles = list(
        (await state["session"].scalars(select(ManagedRole).order_by(ManagedRole.name))).all()
    )
    visible_roles = [
        role for role in roles if not role.account_id or role.account_id in account_ids
    ]
    question = state.get("user_input", "")
    direct_matches = [
        role
        for role in visible_roles
        if _role_value_in_question(question, role.name)
        or _role_value_in_question(question, role.role_id)
    ]
    if direct_matches:
        direct_matches.sort(
            key=lambda role: max(len(role.name or ""), len(role.role_id or "")), reverse=True
        )
        role = direct_matches[0]
        return role, role.name or role.role_id, visible_roles
    if _is_future_query(question) or _has_explicit_date_range(question) or _asks_all_accounts(question):
        return None, "", visible_roles
    query_hint = _role_query_hint(question)
    if query_hint:
        normalized_hint = _normalize_role_reference(query_hint)
        exact_matches = [
            role
            for role in visible_roles
            if normalized_hint
            in {
                _normalize_role_reference(role.name),
                _normalize_role_reference(role.role_id),
            }
        ]
        if exact_matches:
            exact_matches.sort(key=lambda role: len(role.name or ""), reverse=True)
            role = exact_matches[0]
            return role, role.name or role.role_id, visible_roles
        return None, query_hint, visible_roles
    if _is_context_followup(question):
        context_role = (state.get("conversation_context") or {}).get("role") or {}
        context_values = {
            _normalize_role_reference(context_role.get("managed_role_id", "")),
            _normalize_role_reference(context_role.get("role_id", "")),
            _normalize_role_reference(context_role.get("name", "")),
        }
        context_matches = [
            role
            for role in visible_roles
            if _normalize_role_reference(role.id) in context_values
            or _normalize_role_reference(role.role_id) in context_values
            or _normalize_role_reference(role.name) in context_values
        ]
        if context_matches:
            role = context_matches[0]
            return role, role.name or role.role_id, visible_roles
    return None, _role_query_hint(question), visible_roles


def _role_filter_payload(role: ManagedRole | None, requested: str) -> dict[str, Any]:
    return {
        "requested": requested,
        "matched": role is not None,
        "name": role.name if role is not None else "",
        "role_id": role.role_id if role is not None else "",
        "managed_role_id": role.id if role is not None else "",
    }


async def _role_scoped_accounts(
    state: ReadonlyAgentState,
) -> tuple[set[str], ManagedRole | None, str]:
    account_ids = await _scope(state)
    role, role_label, _ = await _resolve_role_filter(state, account_ids)
    if role is not None:
        account_ids &= {role.account_id} if role.account_id else set()
    return account_ids, role, role_label


def _role_not_found_result(role_label: str, subject: str) -> dict[str, Any]:
    return {
        "answer": f"未找到角色“{role_label}”，无法查询{subject}。请使用账号管理中的角色名或 roleId 重试。",
        "cards": [],
        "table": [],
        "role_filter": _role_filter_payload(None, role_label),
        "warnings": [f"未找到角色“{role_label}”，已停止查询其他角色数据。"],
        "sources": ["managed_roles"],
        "links": [{"label": "打开账号管理", "path": "/accounts"}],
    }


def _task_type_filter(text: str) -> str | None:
    lowered = re.sub(r"\s+", "", text.lower())
    if "自动发帖" in lowered or "发帖任务" in lowered or "posttask" in lowered:
        return "x.post.publish"
    if "自动回复" in lowered or "回复任务" in lowered or "replytask" in lowered:
        return "x.reply.draft"
    if "自动评论" in lowered or "评论任务" in lowered or "commenttask" in lowered:
        return "x.reply.draft"
    if (
        "自动浏览互动" in lowered
        or "浏览互动任务" in lowered
        or "互动任务" in lowered
        or "engagementtask" in lowered
    ):
        return "x.engagement.run"
    return None


def _task_date_filter(state: ReadonlyAgentState) -> tuple[str, str] | None:
    text = state.get("user_input", "")
    has_explicit_range = (
        state.get("start_date")
        or state.get("end_date")
        or re.search(
            r"(?:最近|近\s*\d+\s*天|今天|昨天|本周|last|today|yesterday|this week)", text.lower()
        )
    )
    if has_explicit_range:
        return _date_range(text, state.get("start_date"), state.get("end_date"))
    if _is_context_followup(text):
        date_range = (state.get("conversation_context") or {}).get("date_range") or {}
        if date_range.get("start") and date_range.get("end"):
            return str(date_range["start"]), str(date_range["end"])
    return None


def _date_range_for_state(state: ReadonlyAgentState) -> tuple[str, str]:
    text = state.get("user_input", "")
    has_explicit_range = (
        state.get("start_date")
        or state.get("end_date")
        or re.search(
            r"(?:最近|近\s*\d+\s*天|今天|昨天|本周|last|today|yesterday|this week)", text.lower()
        )
    )
    if not has_explicit_range and _is_context_followup(text):
        date_range = (state.get("conversation_context") or {}).get("date_range") or {}
        if date_range.get("start") and date_range.get("end"):
            return str(date_range["start"]), str(date_range["end"])
    return _date_range(text, state.get("start_date"), state.get("end_date"))


def _task_in_date_range(task: Task, date_range: tuple[str, str] | None) -> bool:
    if date_range is None:
        return True
    if task.updated_at is None:
        return False
    updated_at = task.updated_at
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=UTC)
    updated_date = updated_at.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
    return date_range[0] <= updated_date <= date_range[1]


def _task_filter_payload(
    task_type: str | None, date_range: tuple[str, str] | None
) -> dict[str, Any]:
    return {
        "type": task_type or "",
        "label": _task_type_label(task_type) if task_type else "",
        "start_date": date_range[0] if date_range else "",
        "end_date": date_range[1] if date_range else "",
    }


def _asks_current_task_templates(text: str) -> bool:
    lowered = re.sub(r"\s+", "", text.lower())
    return _contains_any(
        lowered, ("现在有哪些任务", "当前有哪些任务", "目前有哪些任务", "现在的任务", "当前的任务")
    ) and not _contains_any(lowered, ("执行", "历史", "最近执行"))


def _tasks_for_role(tasks: list[Task], role: ManagedRole) -> list[Task]:
    role_values = {str(value).strip() for value in (role.id, role.role_id) if str(value).strip()}
    for_task: list[Task] = []
    for task in tasks:
        params = task.params or {}
        task_role_values = {
            str(params.get(key, "")).strip()
            for key in ("role_id", "managed_role_id")
            if str(params.get(key, "")).strip()
        }
        target_accounts = {
            str(item).strip() for item in task.target_accounts or [] if str(item).strip()
        }
        if task_role_values & role_values or (
            role.account_id and role.account_id in target_accounts
        ):
            for_task.append(task)
    return for_task


def _templates_for_role(templates: list[TaskTemplate], role: ManagedRole) -> list[TaskTemplate]:
    role_values = {str(value).strip() for value in (role.id, role.role_id) if str(value).strip()}
    matched: list[TaskTemplate] = []
    for template in templates:
        params = template.params or {}
        template_role_values = {
            str(params.get(key, "")).strip()
            for key in ("role_id", "managed_role_id")
            if str(params.get(key, "")).strip()
        }
        targets = {
            str(item).strip() for item in template.target_accounts or [] if str(item).strip()
        }
        if template_role_values & role_values or (role.account_id and role.account_id in targets):
            matched.append(template)
    return matched


async def _visible_tasks(
    state: ReadonlyAgentState, tasks: list[Task], account_ids: set[str]
) -> list[Task]:
    operational_tasks = [
        task for task in tasks if not bool((task.params or {}).get("exclude_from_operations_stats"))
    ]
    if settings.shared_workspace or await has_full_account_scope(state["session"], state["user"]):
        return operational_tasks
    return [task for task in operational_tasks if set(task.target_accounts or []) & account_ids]


def _task_scope_counts(tasks: list[Task], account_ids: set[str]) -> dict[str, int]:
    account_related = 0
    unassigned = 0
    unmatched = 0
    for task in tasks:
        targets = {str(item).strip() for item in task.target_accounts or [] if str(item).strip()}
        if not targets:
            unassigned += 1
        elif targets & account_ids:
            account_related += 1
        else:
            unmatched += 1
    return {
        "all_tasks": len(tasks),
        "account_related_tasks": account_related,
        "unassigned_tasks": unassigned,
        "unmatched_tasks": unmatched,
    }


def _metric_coverage(start_date: str, end_date: str, observed_dates: set[str]) -> dict[str, Any]:
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    expected_dates = [
        (start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)
    ]
    observed = sorted(set(observed_dates) & set(expected_dates))
    missing = [item for item in expected_dates if item not in observed]
    coverage_rate = round(len(observed) / len(expected_dates) * 100, 1) if expected_dates else 0
    return {
        "start_date": start_date,
        "end_date": end_date,
        "expected_days": len(expected_dates),
        "observed_days": len(observed),
        "observed_dates": observed,
        "missing_dates": missing,
        "coverage_rate": coverage_rate,
    }


def _task_query():
    return (
        select(Task)
        .options(
            load_only(
                Task.id,
                Task.type,
                Task.status,
                Task.target_accounts,
                Task.params,
                Task.last_error,
                Task.updated_at,
            )
        )
        .order_by(Task.updated_at.desc())
    )


async def run_data_agent(state: ReadonlyAgentState) -> dict[str, Any]:
    session = state["session"]
    if _is_future_query(state.get("user_input", "")):
        return _date_error_result(
            "当前系统没有未来运营预测数据，未展示历史数据。请改为查询历史日期，或使用预测分析模块。",
            source="query_parser",
        )
    try:
        start_date, end_date = _date_range_for_state(state)
    except (TypeError, ValueError) as exc:
        return _date_error_result(str(exc))
    account_ids, role, role_label = await _role_scoped_accounts(state)
    role_requested = bool(role_label)
    if role_requested and role is None:
        return _role_not_found_result(role_label, "数据")
    if not account_ids:
        return {
            "answer": "当前账号范围内没有可查询的账号。请先在账号管理中绑定可访问账号。",
            "warnings": ["没有可访问账号"],
            "sources": ["x_accounts"],
            "coverage": _metric_coverage(start_date, end_date, set()),
            "role_filter": _role_filter_payload(role, role_label),
        }

    accounts = list(
        (
            await session.scalars(
                select(XAccount).where(XAccount.id.in_(account_ids)).order_by(XAccount.username)
            )
        ).all()
    )
    operation_metrics = await build_operation_metrics(session, account_ids, start_date, end_date)
    operation_summary = operation_metrics["summary"]
    quality = operation_metrics["quality"]
    totals = {
        "posts": int(operation_summary["new_post_count"]),
        "replies": int(operation_summary["received_comment_count"]),
        "published_comments": int(operation_summary["published_comment_count"]),
        "likes": int(operation_summary["new_likes"]),
        "reposts": int(operation_summary["new_reposts"]),
        "views": int(operation_summary["new_views"]),
        "engagement": int(operation_summary["new_engagement"]),
    }
    tasks = list((await session.scalars(_task_query())).all())
    task_rows = await _visible_tasks(state, tasks, account_ids)
    if role is not None:
        task_rows = _tasks_for_role(task_rows, role)
    task_type = _task_type_filter(state.get("user_input", ""))
    date_range = _task_date_filter(state)
    if task_type:
        task_rows = [task for task in task_rows if task.type == task_type]
    if date_range:
        task_rows = [task for task in task_rows if _task_in_date_range(task, date_range)]
    task_scope = _task_scope_counts(task_rows, account_ids)
    metric_by_account = operation_metrics.get("accounts", {})
    table = [
        {
            "account": account.username,
            "status": account.status,
            "likes": metric_by_account.get(account.id, {}).get("new_likes", 0),
            "replies": metric_by_account.get(account.id, {}).get("received_comments", 0),
            "posts": metric_by_account.get(account.id, {}).get("new_posts", 0),
            "published_comments": metric_by_account.get(account.id, {}).get("published_comments", 0),
        }
        for account in accounts
    ]
    return {
        "answer": f"已统计 {start_date} 至 {end_date} 的 {len(accounts)} 个账号数据。",
        "cards": [
            {"key": "accounts", "label": "账号数", "value": len(accounts)},
            {"key": "posts", "label": "发帖数", "value": totals["posts"]},
             {"key": "replies", "label": "收到评论数", "value": totals["replies"]},
             {"key": "published_comments", "label": "已发布评论数", "value": totals["published_comments"]},
            {"key": "likes", "label": "互动数", "value": totals["likes"]},
            {"key": "tasks", "label": "任务数", "value": len(task_rows)},
        ],
        "table": table,
        "chart": {
            "type": "metric_summary",
            "range": {"start": start_date, "end": end_date},
            "series": totals,
        },
        "coverage": {
            "accounts": len(accounts),
            "metric_rows": quality["metric_rows"],
            "metric_days": quality["observed_days"],
            "expected_days": quality["expected_days"],
            "observed_days": quality["observed_days"],
            "missing_dates": quality["missing_dates"],
            "coverage_rate": quality["coverage_rate"],
            "duplicate_snapshot_records": quality["duplicate_snapshot_records"],
            "baseline_missing": quality["baseline_missing"],
            "collected_comment_records": operation_summary["collected_comment_records"],
            "new_post_count": operation_summary["new_post_count"],
            "published_comment_count": operation_summary["published_comment_count"],
            "received_comment_count": operation_summary["received_comment_count"],
            "new_views": operation_summary["new_views"],
            "new_likes": operation_summary["new_likes"],
            "new_reposts": operation_summary["new_reposts"],
            "new_engagement": operation_summary["new_engagement"],
            "comment_task_success_rate": operation_summary["comment_task_success_rate"],
            "start_date": start_date,
            "end_date": end_date,
        },
        "task_scope": task_scope,
        "role_filter": _role_filter_payload(role, role_label if role_requested else ""),
        "task_filter": _task_filter_payload(task_type, date_range),
        "sources": ["x_accounts", "analysis_items", "metrics_daily", "social_action_events", "tasks", "operation_metrics"],
        "links": [{"label": "打开数据可视化", "path": "/analysis"}],
    }


def _task_status_label(status: str) -> str:
    return {
        "success": "成功",
        "partial_success": "部分完成",
        "failed": "失败",
        "cancelled": "已取消",
        "running": "执行中",
        "queued": "排队中",
        "pending": "待执行",
        "pending_approval": "待审批",
    }.get(status, status or "未知")


def _task_type_label(task_type: str) -> str:
    return {
        "x.post.publish": "自动发帖",
        "x.engagement.run": "自动浏览互动",
        "x.reply.draft": "自动评论",
        "x.reply.run": "自动评论",
    }.get(task_type, task_type or "未知任务")


def _summarize_task_issue(status: str, raw_error: str | None) -> dict[str, str]:
    """Convert executor internals into an operator-facing issue and next step."""
    error = (raw_error or "").replace("\r", "").strip()
    lowered = error.lower()
    if status == "cancelled":
        return {
            "category": "任务已取消",
            "summary": "任务模板已暂停或删除",
            "action": "确认是否需要恢复模板后重新创建任务",
        }
    if "already has an active browser task" in lowered:
        return {
            "category": "浏览器任务冲突",
            "summary": "该角色已有浏览器任务正在占用",
            "action": "等待现有任务结束，再为该角色安排下一项浏览器任务",
        }
    if "profile" in lowered and "busy" in lowered:
        return {
            "category": "浏览器任务冲突",
            "summary": "该浏览器 Profile 当前正在被其他任务占用",
            "action": "等待占用任务结束后再安排下一项任务",
        }
    if "no browser profile is bound" in lowered or "browser profile is not bound" in lowered:
        return {
            "category": "浏览器环境未绑定",
            "summary": "目标账号没有绑定可用的浏览器 Profile",
            "action": "在浏览器环境中完成账号与 Profile 绑定后再执行任务",
        }
    if "web account is paused" in lowered or "web account is disabled" in lowered:
        return {
            "category": "Web 账号已停用",
            "summary": "Web 系统账号执行开关未启用",
            "action": "在账号管理中启用 Web 执行状态后再运行任务",
        }
    if "timed out after" in lowered or "timeout" in lowered:
        return {
            "category": "执行超时",
            "summary": "外部执行进程在时限内未完成",
            "action": "检查浏览器响应和网络后，再决定是否重新执行",
        }
    if "is disabled" in lowered and "role" in lowered:
        return {
            "category": "角色已停用",
            "summary": "参考执行系统中的角色处于停用状态",
            "action": "启用角色并确认浏览器环境后再创建任务",
        }
    if "unknown roleid" in lowered:
        return {
            "category": "角色映射缺失",
            "summary": "任务中的角色 ID 未在参考执行系统中找到",
            "action": "核对角色 ID，并同步角色配置后重新创建任务",
        }
    if "external execution is disabled" in lowered:
        return {
            "category": "外部执行受限",
            "summary": "当前系统策略禁止调用外部执行器",
            "action": "由管理员确认执行策略后再处理，不自动开启执行权限",
        }
    if not error:
        return {
            "category": "失败原因待确认",
            "summary": "未记录可识别的失败信息",
            "action": "打开任务详情查看执行日志",
        }
    return {
        "category": "执行异常",
        "summary": error.splitlines()[-1][:160],
        "action": "打开任务详情查看完整日志后处理",
    }


def _load_external_account_entries() -> dict[str, dict[str, Any]]:
    """Read the legacy registry only for source-status diagnostics."""
    try:
        payload = json.loads(Path(settings.existing_accounts_path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    entries = payload.get("accounts", []) if isinstance(payload, dict) else []
    return {
        str(entry.get("accountId", "")).strip(): entry
        for entry in entries
        if isinstance(entry, dict) and str(entry.get("accountId", "")).strip()
    }


def _account_diagnostics(
    accounts: list[XAccount], profiles: list[BrowserProfile]
) -> list[dict[str, Any]]:
    external_entries = _load_external_account_entries()
    profiles_by_account = {
        profile.account_id: profile for profile in profiles if profile.account_id
    }
    diagnostics: list[dict[str, Any]] = []
    for account in accounts:
        metadata = account.metadata_json or {}
        source_id = str(metadata.get("source_account_id", "")).strip()
        external_entry = external_entries.get(source_id) if source_id else None
        profile = profiles_by_account.get(account.id)
        issues: list[str] = []
        if str(account.status) != "active":
            issues.append(f"控制台账号状态为{_account_status_label(str(account.status))}")
        if source_id and external_entry is None and profile is None:
            issues.append("外部执行系统中未找到该账号")
        if profile is None:
            issues.append("未绑定浏览器环境")
        elif str(profile.status) != "active":
            issues.append(f"浏览器环境状态为{profile.status}")
        diagnostics.append(
            {
                "account_id": account.id,
                "username": account.username,
                "display_name": account.display_name,
                "console_status": str(account.status),
                "source_account_id": source_id,
                "external_status": (
                    "enabled"
                    if external_entry is not None and bool(external_entry.get("enabled", True))
                    else "disabled"
                    if external_entry is not None
                    else "missing"
                    if source_id
                    else "unknown"
                ),
                "profile_status": str(profile.status) if profile is not None else "unbound",
                "source_note": (
                    "旧系统账号已停用，仅供参考，不影响 Web 执行"
                    if external_entry is not None and not bool(external_entry.get("enabled", True))
                    else "当前以浏览器环境绑定为准，旧系统注册表未找到该账号"
                    if external_entry is None and profile is not None
                    else ""
                ),
                "issues": issues,
            }
        )
    return diagnostics


def _account_status_label(status: str) -> str:
    return {"active": "正常", "paused": "已暂停", "disabled": "已停用"}.get(
        status, status or "未知"
    )


async def run_status_agent(state: ReadonlyAgentState) -> dict[str, Any]:
    session = state["session"]
    if _is_future_query(state.get("user_input", "")):
        return _date_error_result(
            "当前系统没有未来任务状态数据，未展示历史任务。请改为查询历史日期。",
            source="query_parser",
        )
    try:
        requested_task_date_range = _task_date_filter(state)
    except (TypeError, ValueError) as exc:
        return _date_error_result(str(exc))
    account_ids, role, role_label = await _role_scoped_accounts(state)
    role_requested = bool(role_label)
    if role_requested and role is None:
        return {
            "answer": f"未找到角色“{role_label}”的任务。请使用角色管理中的角色名或 roleId 查询，未展示其他角色的任务。",
            "cards": [
                {"key": "tasks", "label": "任务总数", "value": 0},
                {"key": "active_tasks", "label": "进行中", "value": 0},
                {"key": "failed_tasks", "label": "失败任务", "value": 0},
                {"key": "successful_tasks", "label": "成功任务", "value": 0},
            ],
            "table": [],
            "error_groups": [],
            "task_scope": {
                "all_tasks": 0,
                "account_related_tasks": 0,
                "unassigned_tasks": 0,
                "unmatched_tasks": 0,
            },
            "role_filter": _role_filter_payload(None, role_label),
            "sources": ["managed_roles"],
            "warnings": [f"未找到角色“{role_label}”，已停止查询其他角色任务。"],
            "links": [{"label": "打开账号管理", "path": "/accounts"}],
        }
    if role is not None and role.account_id:
        account_ids &= {role.account_id}
    accounts = (
        list((await session.scalars(select(XAccount).where(XAccount.id.in_(account_ids)))).all())
        if account_ids
        else []
    )
    profiles = (
        list(
            (
                await session.scalars(
                    select(BrowserProfile).where(BrowserProfile.account_id.in_(account_ids))
                )
            ).all()
        )
        if account_ids
        else []
    )
    tasks = list((await session.scalars(_task_query())).all())
    task_rows = await _visible_tasks(state, tasks, account_ids)
    if role is not None:
        task_rows = _tasks_for_role(task_rows, role)
    task_type = _task_type_filter(state.get("user_input", ""))
    date_range = requested_task_date_range
    if task_type:
        task_rows = [task for task in task_rows if task.type == task_type]
    if date_range:
        task_rows = [task for task in task_rows if _task_in_date_range(task, date_range)]
    current_template_view = _asks_current_task_templates(state.get("user_input", ""))
    templates: list[TaskTemplate] = []
    if current_template_view:
        templates = list(
            (
                await session.scalars(
                    select(TaskTemplate).order_by(TaskTemplate.updated_at.desc()).limit(100)
                )
            ).all()
        )
        if not (settings.shared_workspace or await has_full_account_scope(session, state["user"])):
            templates = [
                template
                for template in templates
                if set(template.target_accounts or []) & account_ids
            ]
        if role is not None:
            templates = _templates_for_role(templates, role)
        if task_type:
            templates = [template for template in templates if template.type == task_type]
        task_rows = []
    task_scope = _task_scope_counts(task_rows, account_ids)
    active_statuses = {
        "pending",
        "pending_approval",
        "approved",
        "queued",
        "running",
        "needs_review",
        "changes_requested",
    }
    active_tasks = [task for task in task_rows if task.status in active_statuses]
    failed_tasks = [task for task in task_rows if task.status == "failed"]
    successful_tasks = [task for task in task_rows if task.status == "success"]
    partial_tasks = [task for task in task_rows if task.status == "partial_success"]
    cancelled_tasks = [task for task in task_rows if task.status == "cancelled"]
    terminal_task_count = len(successful_tasks) + len(failed_tasks) + len(partial_tasks) + len(cancelled_tasks)
    error_groups_by_key: dict[tuple[str, str, str], int] = {}
    for task in failed_tasks:
        issue = _summarize_task_issue(task.status, task.last_error)
        key = (issue["category"], issue["summary"], issue["action"])
        error_groups_by_key[key] = error_groups_by_key.get(key, 0) + 1
    error_groups = [
        {"category": category, "reason": summary, "action": action, "count": count}
        for (category, summary, action), count in sorted(
            error_groups_by_key.items(), key=lambda item: item[1], reverse=True
        )[:3]
    ]
    redis_ok = False
    redis_message = "Redis 不可用"
    try:
        await asyncio.to_thread(
            Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2).ping
        )
        redis_ok = True
        redis_message = "Redis 已连接"
    except (RedisError, OSError, ValueError) as exc:
        redis_message = f"Redis 不可用：{str(exc)[:120]}"
    account_status: dict[str, int] = {}
    for account in accounts:
        account_status[account.status] = account_status.get(account.status, 0) + 1
    profile_status: dict[str, int] = {}
    for profile in profiles:
        profile_status[profile.status] = profile_status.get(profile.status, 0) + 1
    healthy_profiles = sum(1 for profile in profiles if profile.status == "active")
    profile_account_ids = {profile.account_id for profile in profiles if profile.account_id}
    accounts_without_profile = [
        account.username for account in accounts if account.id not in profile_account_ids
    ]
    inactive_profiles = [profile.profile_id for profile in profiles if profile.status != "active"]
    account_diagnostics = _account_diagnostics(accounts, profiles)
    account_issues = [item for item in account_diagnostics if item["issues"]]
    model = model_health(probe=False).get("llm", {})
    task_display_rows = task_rows
    if _contains_any(state.get("user_input", "").lower(), ("失败", "错误", "异常", "failed", "error")):
        task_display_rows = sorted(
            task_rows,
            key=lambda task: (
                task.status != "failed",
                -(task.updated_at.timestamp() if task.updated_at else 0),
            ),
        )
    recent_tasks = [
        {
            "任务类型": _task_type_label(task.type),
            "状态": _task_status_label(task.status),
            "账号数": len(task.target_accounts or []),
            "最近更新": task.updated_at.isoformat() if task.updated_at else "",
            "问题": _summarize_task_issue(task.status, task.last_error)["summary"]
            if task.status in {"failed", "cancelled"}
            else "-",
            "建议处理": _summarize_task_issue(task.status, task.last_error)["action"]
            if task.status in {"failed", "cancelled"}
            else "-",
        }
        for task in task_display_rows[:10]
    ]
    if current_template_view:
        recent_tasks = [
            {
                "任务类型": _task_type_label(template.type),
                "状态": "已启用" if template.enabled else "已暂停",
                "账号数": len(template.target_accounts or []),
                "最近更新": template.updated_at.isoformat() if template.updated_at else "",
                "问题": "-",
                "建议处理": "-",
            }
            for template in templates[:10]
        ]
    scope_label = f"角色 {role.name}" if role is not None else "当前账号范围"
    warnings = [] if redis_ok else [redis_message]
    if account_issues:
        warnings.append(
            f"有 {len(account_issues)} 个账号信息异常："
            + "；".join(
                f"{item['username']}（{'、'.join(item['issues'][:2])}）"
                for item in account_issues[:3]
            )
        )
    if failed_tasks:
        warnings.append(f"{scope_label}内有 {len(failed_tasks)} 个失败任务，请查看最近任务明细。")
    if accounts_without_profile:
        warnings.append(
            f"有 {len(accounts_without_profile)} 个账号未绑定浏览器环境：{', '.join(accounts_without_profile[:5])}。"
        )
    if inactive_profiles:
        warnings.append(f"有 {len(inactive_profiles)} 个已绑定浏览器环境不可用。")
    if task_scope["unassigned_tasks"]:
        warnings.append(
            f"有 {task_scope['unassigned_tasks']} 个任务未分配账号，已纳入全部任务统计。"
        )
    if task_scope["unmatched_tasks"]:
        warnings.append(
            f"有 {task_scope['unmatched_tasks']} 个任务的目标账号未在当前账号表中找到。"
        )
    return {
        "answer": (
            f"{scope_label}当前有 {len(templates)} 个任务，其中已启用 {sum(1 for template in templates if template.enabled)} 个、已暂停 {sum(1 for template in templates if not template.enabled)} 个。"
            if current_template_view
            else f"{scope_label}共有 {len(task_rows)} 个任务，其中进行中 {len(active_tasks)} 个、失败 {len(failed_tasks)} 个、成功 {len(successful_tasks)} 个、部分完成 {len(partial_tasks)} 个、已取消 {len(cancelled_tasks)} 个。"
        )
        + f"账号 {len(accounts)} 个，已绑定浏览器环境 {len(profiles)} 个，其中 {healthy_profiles} 个可用、{len(accounts_without_profile)} 个账号未绑定，{redis_message}。"
        + (f"账号信息异常 {len(account_issues)} 个。" if account_issues else ""),
        "cards": [
            {
                "key": "tasks",
                "label": "任务数量" if current_template_view else "任务总数",
                "value": len(templates) if current_template_view else len(task_rows),
            },
            {
                "key": "active_tasks",
                "label": "已启用" if current_template_view else "进行中",
                "value": sum(1 for template in templates if template.enabled)
                if current_template_view
                else len(active_tasks),
            },
            {
                "key": "paused_tasks",
                "label": "已暂停",
                "value": sum(1 for template in templates if not template.enabled),
            }
            if current_template_view
            else {"key": "failed_tasks", "label": "失败任务", "value": len(failed_tasks)},
            *(
                []
                if current_template_view
                else [
                    {"key": "successful_tasks", "label": "成功任务", "value": len(successful_tasks)},
                    {"key": "partial_tasks", "label": "部分完成", "value": len(partial_tasks)},
                    {"key": "cancelled_tasks", "label": "已取消", "value": len(cancelled_tasks)},
                    {
                        "key": "success_rate",
                        "label": "成功率",
                        "value": round(len(successful_tasks) / terminal_task_count * 100, 1)
                        if terminal_task_count
                        else None,
                    },
                    {
                        "key": "failure_rate",
                        "label": "失败率",
                        "value": round(len(failed_tasks) / terminal_task_count * 100, 1)
                        if terminal_task_count
                        else None,
                    },
                    {
                        "key": "partial_rate",
                        "label": "部分完成率",
                        "value": round(len(partial_tasks) / terminal_task_count * 100, 1)
                        if terminal_task_count
                        else None,
                    },
                ]
            ),
            {
                "key": "accounts",
                "label": "账号数",
                "value": len(accounts),
                "status": account_status,
            },
            {
                "key": "profiles",
                "label": "浏览器环境",
                "value": len(profiles),
                "healthy": healthy_profiles,
                "status": profile_status,
            },
            {
                "key": "unbound_accounts",
                "label": "未绑定环境",
                "value": len(accounts_without_profile),
            },
            {
                "key": "redis",
                "label": "Redis",
                "value": "正常" if redis_ok else "异常",
                "ok": redis_ok,
            },
            {
                "key": "model",
                "label": "模型配置",
                "value": model.get("status", "unknown"),
                "ok": bool(model.get("configured")),
            },
        ],
        "table": recent_tasks,
        "error_groups": error_groups,
        "task_scope": task_scope,
        "task_view": "templates" if current_template_view else "executions",
        "account_diagnostics": account_diagnostics,
        "role_filter": _role_filter_payload(role, role_label if role_requested else ""),
        "task_filter": _task_filter_payload(task_type, date_range),
        "sources": ["tasks", "x_accounts", "browser_profiles", "redis", "model_health"],
        "warnings": warnings,
        "links": [
            {"label": "打开任务中心", "path": "/tasks"},
            {"label": "打开浏览器环境", "path": "/browser-profiles"},
            {"label": "打开系统设置", "path": "/settings"},
        ],
    }


def _analysis_kind(text: str) -> tuple[str, str]:
    lowered = text.lower()
    if "竞品" in lowered or "competitor" in lowered:
        return "competitor", "x.competitor.analyze"
    if "主贴" in lowered or "主帖" in lowered or "main post" in lowered:
        return "main_post", "x.main_post.analyze"
    if "回复" in lowered or "reply" in lowered:
        return "reply", "x.reply.analyze"
    return "engagement", "x.engagement.analyze"


def _asks_account_comparison(text: str) -> bool:
    lowered = text.lower()
    return _contains_any(lowered, ("账号", "账户", "账号对比", "横向对比", "account", "accounts"))


def _dedupe_analysis_items(
    items: list[AnalysisItem], runs: list[AnalysisRun]
) -> list[AnalysisItem]:
    """Keep the newest snapshot for each account/post before aggregating metrics."""
    run_accounts = {run.id: run.account_id for run in runs}
    ordered = sorted(
        items,
        key=lambda item: item.created_at.timestamp() if item.created_at else 0,
        reverse=True,
    )
    seen: set[tuple[str, str]] = set()
    unique: list[AnalysisItem] = []
    for item in ordered:
        account_id = item.account_id or run_accounts.get(item.run_id) or ""
        platform_id = item.platform_id or item.item_key
        key = (account_id, platform_id)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return sorted(unique, key=lambda item: int(item.engagement or 0), reverse=True)


async def _account_comparison_table(
    session: AsyncSession,
    items: list[AnalysisItem],
    runs: list[AnalysisRun],
) -> tuple[list[dict[str, Any]], int]:
    run_accounts = {run.id: run.account_id for run in runs if run.account_id}
    grouped: dict[str, dict[str, int]] = {}
    unattributed = 0
    for item in items:
        account_id = item.account_id or run_accounts.get(item.run_id)
        if not account_id:
            unattributed += 1
            continue
        row = grouped.setdefault(
            account_id, {"items": 0, "likes": 0, "replies": 0, "reposts": 0, "views": 0}
        )
        row["items"] += 1
        for key in ("likes", "replies", "reposts", "views"):
            row[key] += int(getattr(item, key) or 0)
    if not grouped:
        return [], unattributed
    accounts = {
        account.id: account
        for account in await session.scalars(select(XAccount).where(XAccount.id.in_(grouped)))
    }
    table: list[dict[str, Any]] = []
    for account_id, values in grouped.items():
        account = accounts.get(account_id)
        engagement = values["likes"] + values["replies"] + values["reposts"]
        views = values["views"]
        table.append(
            {
                "account": account.username if account else account_id,
                "account_id": account_id,
                "items": values["items"],
                "likes": values["likes"],
                "replies": values["replies"],
                "reposts": values["reposts"],
                "views": views,
                "engagement": engagement,
                "engagement_rate": round(engagement / views * 100, 2) if views else None,
            }
        )
    table.sort(key=lambda row: (row["engagement"], row["views"]), reverse=True)
    return table, unattributed


async def run_analysis_agent(state: ReadonlyAgentState) -> dict[str, Any]:
    session = state["session"]
    if _is_future_query(state.get("user_input", "")):
        return _date_error_result(
            "当前系统没有未来分析数据，未展示历史分析结果。请改为查询历史日期。",
            source="query_parser",
        )
    try:
        start_date, end_date = _date_range_for_state(state)
    except (TypeError, ValueError) as exc:
        return _date_error_result(str(exc))
    account_ids, role, role_label = await _role_scoped_accounts(state)
    role_requested = bool(role_label)
    if role_requested and role is None:
        return _role_not_found_result(role_label, "分析数据")
    kind, tool_name = _analysis_kind(state.get("user_input", ""))
    run_kinds = ["main_post", "reply", "engagement"] if kind == "engagement" else [kind]
    runs_query = (
        select(AnalysisRun)
        .where(AnalysisRun.kind.in_(run_kinds))
        .order_by(AnalysisRun.created_at.desc())
        .limit(40)
    )
    runs = list((await session.scalars(runs_query)).all())
    if role is not None:
        runs = [run for run in runs if run.account_id and run.account_id in account_ids]
    elif account_ids:
        runs = [run for run in runs if run.account_id is None or run.account_id in account_ids]
    run_ids = [run.id for run in runs]
    items = (
        list(
            (
                await session.scalars(
                    select(AnalysisItem)
                    .where(
                        AnalysisItem.run_id.in_(run_ids),
                        or_(
                            AnalysisItem.metric_date.is_(None),
                            AnalysisItem.metric_date == "",
                            and_(
                                AnalysisItem.metric_date >= start_date,
                                AnalysisItem.metric_date <= end_date,
                            ),
                        ),
                    )
                    .order_by(AnalysisItem.created_at.desc())
                    .limit(200)
                )
            ).all()
        )
        if run_ids
        else []
    )
    if not items:
        return {
            "answer": f"暂时没有可用的{kind}分析数据，请先在数据可视化模块导入或采集数据。",
            "warnings": ["没有可用分析数据"],
            "sources": ["analysis_runs", "analysis_items"],
            "coverage": {
                "kind": kind,
                "runs": len(runs),
                "items": 0,
                "account_scope": len(account_ids),
            },
            "role_filter": _role_filter_payload(role, role_label if role_requested else ""),
            "links": [{"label": "打开数据可视化", "path": "/analysis"}],
        }
    items = _dedupe_analysis_items(items, runs)
    undated_items = sum(1 for item in items if not item.metric_date)
    payload_items = [
        {
            "id": item.platform_id or item.item_key,
            "account_id": item.account_id
            or next((run.account_id for run in runs if run.id == item.run_id), ""),
            "text": item.text,
            "likes": item.likes,
            "replies": item.replies,
            "reposts": item.reposts,
            "views": item.views,
            "engagement": item.engagement,
            "author_handle": item.author_handle,
            "parent_author_handle": item.parent_author_handle,
        }
        for item in items
    ]
    result = execute_registered_tool(
        tool_name,
        {"items": payload_items, "events": payload_items, "replies": payload_items},
        ToolContext(request_id=f"agent-analysis-{state['user'].id}", user_id=state["user"].id),
    )
    if not result.success:
        return {
            "answer": result.message or "分析执行失败。",
            "warnings": [result.error_code or "ANALYSIS_FAILED"],
            "sources": ["analysis_items"],
        }
    summary = result.data.get("totals", {})
    comparison_table: list[dict[str, Any]] = []
    unattributed_items = 0
    if _asks_account_comparison(state.get("user_input", "")):
        comparison_table, unattributed_items = await _account_comparison_table(session, items, runs)
        if not comparison_table:
            result_warnings = ["当前分析样本没有可用的账号归属，暂时无法进行账号排名。"]
        else:
            result_warnings = []
    else:
        result_warnings = []
    if undated_items:
        result_warnings.append(
            f"有 {undated_items} 条分析记录缺少日期，已纳入结果但无法进行严格日期归属。"
        )
    return {
        "answer": f"已基于 {len(items)} 条{kind}数据完成分析。",
        "cards": [
            {"key": key, "label": key, "value": value}
            for key, value in summary.items()
            if isinstance(value, (int, float))
        ],
        "table": (comparison_table or result.data.get("top_posts", []))[:10],
        "chart": {"type": "analysis_summary", "kind": kind, "totals": summary},
        "coverage": {
            "kind": kind,
            "runs": len(runs),
            "items": len(items),
            "start_date": start_date,
            "end_date": end_date,
            "undated_items": undated_items,
            "attributed_items": len(items) - unattributed_items,
            "unattributed_items": unattributed_items,
            "account_scope": len(account_ids),
        },
        "role_filter": _role_filter_payload(role, role_label if role_requested else ""),
        "warnings": result_warnings,
        "sources": ["analysis_runs", "analysis_items", tool_name],
        "links": [{"label": "查看分析详情", "path": "/analysis"}],
    }


def _content_media_type(text: str) -> str | None:
    lowered = text.lower()
    if "视频" in lowered or "video" in lowered:
        return "video"
    if "图片" in lowered or "图像" in lowered or "image" in lowered:
        return "image"
    return None


async def run_content_agent(state: ReadonlyAgentState) -> dict[str, Any]:
    session = state["session"]
    account_ids, role, role_label = await _role_scoped_accounts(state)
    role_requested = bool(role_label)
    if role_requested and role is None:
        return _role_not_found_result(role_label, "内容素材")

    question = state.get("user_input", "")
    lowered = question.lower()
    asset_requested = _contains_any(lowered, ("素材", "视频", "图片", "media", "asset"))
    content_requested = _contains_any(lowered, ("文案", "内容", "copy"))
    media_type = _content_media_type(question)
    available_only = "可用" in question and "不可用" not in question
    used_filter: bool | None = None
    if "未使用" in question or "未用" in question:
        used_filter = False
    elif "已使用" in question:
        used_filter = True

    roles_query = select(ManagedRole).order_by(ManagedRole.name)
    managed_roles = list((await session.scalars(roles_query)).all())
    visible_roles = [
        role_item
        for role_item in managed_roles
        if not role_item.account_id or role_item.account_id in account_ids
    ]
    if role is not None:
        visible_roles = [role]
    role_ids = {role_item.id for role_item in visible_roles}
    assets: list[RoleMediaAsset] = []
    if asset_requested and role_ids:
        assets = list(
            (
                await session.scalars(
                    select(RoleMediaAsset)
                    .where(RoleMediaAsset.role_id.in_(role_ids))
                    .order_by(RoleMediaAsset.created_at.desc())
                    .limit(500)
                )
            ).all()
        )
        if media_type:
            assets = [asset for asset in assets if asset.source_type == media_type]
        if available_only:
            assets = [asset for asset in assets if asset.available]
        if used_filter is not None:
            assets = [asset for asset in assets if asset.used is used_filter]

    content_items: list[ContentItem] = []
    if content_requested and account_ids:
        content_items = list(
            (
                await session.scalars(
                    select(ContentItem)
                    .where(ContentItem.account_id.in_(account_ids))
                    .order_by(ContentItem.created_at.desc())
                    .limit(200)
                )
            ).all()
        )

    role_names = {role_item.id: role_item.name or role_item.role_id for role_item in visible_roles}
    rows: list[dict[str, Any]] = []
    for asset in assets:
        rows.append(
            {
                "记录类型": "素材",
                "角色": role_names.get(asset.role_id, "未知角色"),
                "类型": "视频" if asset.source_type == "video" else "图片",
                "名称": asset.filename or asset.source_id,
                "描述": asset.description.strip() or "暂无描述",
                "状态": "可用" if asset.available else "不可用",
                "使用状态": "已使用" if asset.used else "未使用",
                "更新时间": asset.updated_at.isoformat() if asset.updated_at else "",
            }
        )
    for content in content_items:
        rows.append(
            {
                "记录类型": "文案",
                "角色": next(
                    (
                        role_item.name
                        for role_item in visible_roles
                        if role_item.account_id == content.account_id
                    ),
                    "",
                ),
                "类型": "文案",
                "名称": content.id,
                "描述": content.body[:240],
                "状态": content.status,
                "使用状态": "-",
                "更新时间": content.updated_at.isoformat() if content.updated_at else "",
            }
        )

    available_assets = sum(1 for asset in assets if asset.available)
    video_assets = sum(1 for asset in assets if asset.source_type == "video")
    image_assets = sum(1 for asset in assets if asset.source_type == "image")
    role_filter = _role_filter_payload(role, role_label if role_requested else "")
    return {
        "answer": f"当前范围找到 {len(assets)} 条素材和 {len(content_items)} 条文案记录。"
        if rows
        else "当前范围没有符合条件的素材或文案记录。",
        "cards": [
            {"key": "assets", "label": "素材数", "value": len(assets)},
            {"key": "available_assets", "label": "可用素材", "value": available_assets},
            {"key": "videos", "label": "视频素材", "value": video_assets},
            {"key": "images", "label": "图片素材", "value": image_assets},
            {"key": "content_items", "label": "文案记录", "value": len(content_items)},
        ],
        "table": rows[:20],
        "coverage": {
            "roles": len(visible_roles),
            "asset_rows": len(assets),
            "available_assets": available_assets,
            "video_assets": video_assets,
            "image_assets": image_assets,
            "content_items": len(content_items),
            "account_scope": len(account_ids),
        },
        "role_filter": role_filter,
        "warnings": ["当前范围没有可用素材或文案记录"] if not rows else [],
        "sources": ["role_media_assets", "content_items"],
        "links": [{"label": "打开内容与素材", "path": "/contents"}],
    }


async def run_data_content_agent(state: ReadonlyAgentState) -> dict[str, Any]:
    data_result = await run_data_agent(state)
    content_result = await run_content_agent(state)
    analysis_result: dict[str, Any] = {}
    if _is_analysis_question(state.get("user_input", "")):
        analysis_result = await run_analysis_agent(state)

    cards: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for source in (data_result, content_result, analysis_result):
        for card in source.get("cards", []):
            key = str(card.get("key") or card.get("label") or "")
            if key and key not in seen_keys:
                cards.append(card)
                seen_keys.add(key)

    tables: list[dict[str, Any]] = []
    for title, source in (
        ("账号与指标", data_result),
        ("内容与素材", content_result),
        ("已采集内容表现", analysis_result),
    ):
        rows = source.get("table", [])
        if rows:
            tables.append({"title": title, "rows": rows})

    warnings: list[str] = []
    sources: list[str] = []
    links: list[dict[str, str]] = []
    for source in (data_result, content_result, analysis_result):
        warnings.extend(str(item) for item in source.get("warnings", []))
        sources.extend(str(item) for item in source.get("sources", []))
        links.extend(source.get("links", []))
    unique_links = list(
        {str(link.get("path")): link for link in links if link.get("path")}.values()
    )
    unique_sources = list(dict.fromkeys(sources))
    role_filter = (
        data_result.get("role_filter")
        or content_result.get("role_filter")
        or analysis_result.get("role_filter", {})
    )
    coverage = {
        "account_scope": data_result.get("coverage", {}).get(
            "accounts", data_result.get("coverage", {}).get("account_scope", 0)
        ),
        "metric_rows": data_result.get("coverage", {}).get("metric_rows", 0),
        "metric_days": data_result.get("coverage", {}).get("metric_days", 0),
        "asset_rows": content_result.get("coverage", {}).get("asset_rows", 0),
        "available_assets": content_result.get("coverage", {}).get("available_assets", 0),
        "content_items": content_result.get("coverage", {}).get("content_items", 0),
        "analysis_runs": analysis_result.get("coverage", {}).get("runs", 0),
        "analysis_items": analysis_result.get("coverage", {}).get("items", 0),
    }
    for key in (
        "coverage_rate",
        "expected_days",
        "observed_days",
        "missing_dates",
        "start_date",
        "end_date",
        "collected_comment_records",
        "duplicate_snapshot_records",
        "baseline_missing",
        "new_post_count",
        "published_comment_count",
        "received_comment_count",
        "new_views",
        "new_likes",
        "new_reposts",
        "new_engagement",
        "comment_task_success_rate",
    ):
        if key in data_result.get("coverage", {}):
            coverage[key] = data_result["coverage"][key]
    return {
        "answer": "已汇总账号指标、内容素材和相关表现数据，正在生成综合分析。",
        "cards": cards,
        "table": tables[0]["rows"] if tables else [],
        "tables": tables,
        "chart": analysis_result.get("chart") or data_result.get("chart", {}),
        "coverage": coverage,
        "task_scope": data_result.get("task_scope", {}),
        "task_filter": data_result.get("task_filter", {}),
        "role_filter": role_filter,
        "warnings": list(dict.fromkeys(warnings)),
        "sources": unique_sources,
        "links": unique_links,
    }


async def classify_node(state: ReadonlyAgentState) -> ReadonlyAgentState:
    requested_mode = state.get("mode", "auto")
    mode = _normalize_mode(requested_mode)
    question = state.get("user_input", "")
    if _is_write_request(question):
        return {**state, "intent": "write", "specialist": _canonical_specialist_for_intent("write")}
    if mode == "chat":
        return {**state, "intent": "chat", "specialist": "Conversation Agent"}
    # Automatic mode has already been routed by the top-level Mission Graph.
    # Reuse that allow-listed decision instead of classifying the same request
    # a second time inside the readonly subgraph.  Direct /ask calls still use
    # the legacy local classifier below.
    if requested_mode == "auto":
        routed_intent = str((state.get("supervisor_decision") or {}).get("intent") or "")
        routed_intent = {
            "conversation": "chat",
            "system_status": "status",
            "operations_query": "data",
            "operations_analysis": "analysis",
            "competitor_analysis": "analysis",
            "operations_advice": "advice",
            "content": "content",
        }.get(routed_intent, routed_intent)
        if routed_intent in {"chat", "status", "data", "analysis", "content", "advice"}:
            return {
                **state,
                "intent": routed_intent,
                "specialist": _canonical_specialist_for_intent(routed_intent),
            }
    if mode == "task_environment":
        return {
            **state,
            "intent": "status",
            "specialist": _canonical_specialist_for_intent("status"),
        }
    if requested_mode == "content":
        return {
            **state,
            "intent": "content",
            "specialist": _canonical_specialist_for_intent("content"),
        }
    if mode == "data_content_analysis":
        if _is_analysis_question(question):
            intent = "analysis"
        elif _is_content_question(question):
            intent = "content"
        else:
            intent = "data"
        intent = _route_data_content_question(question, intent)
        return {**state, "intent": intent, "specialist": _canonical_specialist_for_intent(intent)}
    if mode == "operations_advice":
        return {
            **state,
            "intent": "advice",
            "specialist": _canonical_specialist_for_intent("advice"),
        }
    local_route = classify_auto_intent(question)
    if local_route is not None:
        intent, _specialist = local_route
        intent = _route_data_content_question(question, intent)
        return {**state, "intent": intent, "specialist": _canonical_specialist_for_intent(intent)}
    remembered_intent = str((state.get("conversation_context") or {}).get("last_intent") or "")
    if _is_context_followup(question) and remembered_intent in {
        "status",
        "data",
        "analysis",
        "content",
        "data_content",
        "advice",
    }:
        return {
            **state,
            "intent": remembered_intent,
            "specialist": _canonical_specialist_for_intent(remembered_intent),
        }
    routed_mode = await _qwen_route_mode(question)
    if routed_mode == "task_status":
        return {
            **state,
            "intent": "status",
            "specialist": _canonical_specialist_for_intent("status"),
        }
    if routed_mode == "operations_advice":
        return {
            **state,
            "intent": "advice",
            "specialist": _canonical_specialist_for_intent("advice"),
        }
    if routed_mode == "chat":
        return {**state, "intent": "chat", "specialist": _canonical_specialist_for_intent("chat")}
    if routed_mode == "data_content_analysis":
        intent, _ = classify_readonly_intent(question)
        intent = intent if intent in {"data", "analysis", "content"} else "data"
        intent = _route_data_content_question(question, intent)
        return {**state, "intent": intent, "specialist": _canonical_specialist_for_intent(intent)}
    intent, _specialist = classify_readonly_intent(state.get("user_input", ""))
    if intent == "unknown":
        return {**state, "intent": "chat", "specialist": _canonical_specialist_for_intent("chat")}
    intent = _route_data_content_question(question, intent)
    return {**state, "intent": intent, "specialist": _canonical_specialist_for_intent(intent)}


async def _qwen_route_mode(question: str) -> str | None:
    """Classify automatic-mode questions without exposing operational tools."""
    api_key = settings.llm_api_key.get_secret_value()
    model = settings.agent_router_model or settings.llm_model
    if not question.strip() or not api_key or not settings.llm_base_url or not model:
        return None
    try:
        async with httpx.AsyncClient(
            timeout=_readonly_model_timeout(READONLY_ROUTER_TIMEOUT_SECONDS)
        ) as client:
            response = await client.post(
                f"{settings.llm_base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=_model_request_body(
                    {
                        "model": model,
                        "temperature": 0,
                        "max_tokens": 40,
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "You route questions in a read-only X operations assistant. "
                                    'Return JSON only: {"mode":"chat|task_environment|data_content_analysis|operations_advice"}. '
                                    "chat is greetings, casual conversation, or general questions unrelated to operations data; "
                                    "task_environment is task failures/progress, service health, browser, account binding, or runtime status; "
                                    "data_content_analysis is metrics, counts, data lookup, trends, comparison, performance, material, video, image, description, copy, or content-library lookup; "
                                    "operations_advice is recommendations, strategy, optimization, or what the operator should do next. "
                                    "Prefer task_environment for diagnosing failed tasks, and operations_advice when the user asks for actions or suggestions."
                                ),
                            },
                            {"role": "user", "content": question},
                        ],
                    }
                ),
            )
        response.raise_for_status()
        content = str(response.json()["choices"][0]["message"]["content"] or "").strip()
        try:
            parsed = json.loads(
                re.sub(r"^```(?:json)?|```$", "", content, flags=re.IGNORECASE).strip()
            )
            parsed_mode = str(parsed.get("mode", "")) if isinstance(parsed, dict) else ""
            if parsed_mode in {
                "chat",
                "task_environment",
                "task_status",
                "data_content_analysis",
                "data_analysis",
                "content",
                "operations_advice",
            }:
                return {
                    "task_status": "task_environment",
                    "data_analysis": "data_content_analysis",
                    "content": "data_content_analysis",
                }.get(parsed_mode, parsed_mode)
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
        match = re.search(
            r'"mode"\s*:\s*"(chat|task_environment|task_status|data_content_analysis|data_analysis|content|operations_advice)"',
            content,
        )
        if not match:
            return None
        return {
            "task_status": "task_environment",
            "data_analysis": "data_content_analysis",
            "content": "data_content_analysis",
        }.get(match.group(1), match.group(1))
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return None


async def _queue_text(queue: Any, text: str, max_chars: int) -> None:
    if queue is None or not text:
        return
    remaining = max_chars
    for offset in range(0, len(text), 24):
        if remaining <= 0:
            break
        chunk = text[offset : offset + min(24, remaining)]
        await queue.put({"event": "delta", "content": chunk})
        remaining -= len(chunk)


def _compact_answer(answer: str, max_chars: int = ANSWER_MAX_CHARS) -> str:
    normalized = re.sub(r"\r\n?", "\n", str(answer or "")).strip()
    if len(normalized) <= max_chars:
        return normalized
    cutoff = max(1, max_chars - 3)
    candidate = normalized[:cutoff]
    boundary = max(candidate.rfind(mark) for mark in ("。", "！", "？", "\n", ". ", "! ", "? "))
    if boundary >= max_chars // 2:
        candidate = candidate[: boundary + 1]
    return f"{candidate.rstrip()}..."


async def _qwen_stream_completion(request_body: dict[str, Any], queue: Any, max_chars: int) -> str:
    api_key = settings.llm_api_key.get_secret_value()
    pieces: list[str] = []
    async with (
        httpx.AsyncClient(
            timeout=_readonly_model_timeout(READONLY_MODEL_TIMEOUT_SECONDS)
        ) as client,
        client.stream(
            "POST",
            f"{settings.llm_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={**_model_request_body(request_body), "stream": True},
        ) as response,
    ):
        response.raise_for_status()
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                event = json.loads(payload)
            except json.JSONDecodeError:
                continue
            choices = event.get("choices") if isinstance(event, dict) else None
            delta = choices[0].get("delta", {}) if isinstance(choices, list) and choices else {}
            piece = str(delta.get("content", "") or "") if isinstance(delta, dict) else ""
            if not piece:
                continue
            pieces.append(piece)
    answer = _compact_answer("".join(pieces), max_chars)
    await _queue_text(queue, answer, max_chars)
    return answer


async def _qwen_answer(
    state: ReadonlyAgentState,
    result: dict[str, Any],
    model: str,
    role: str,
    stream_queue: Any = None,
) -> str:
    """Use Qwen to explain verified facts, retaining deterministic data as fallback."""
    fallback = _compact_answer(str(result.get("answer", "")))
    api_key = settings.llm_api_key.get_secret_value()
    if not api_key or not settings.llm_base_url or not model:
        _set_model_analysis(
            result, model=model, used=False, fallback=True, reason="模型未配置或配置不完整"
        )
        await _queue_text(stream_queue, fallback, ANSWER_MAX_CHARS)
        return fallback
    result["_model_started_at"] = perf_counter()
    facts = {
        key: result.get(key)
        for key in (
            "cards",
            "table",
            "tables",
            "chart",
            "coverage",
            "task_scope",
            "task_filter",
            "task_view",
            "error_groups",
            "account_diagnostics",
            "warnings",
            "role_filter",
        )
        if result.get(key)
    }
    facts["canonical_answer"] = str(result.get("answer", ""))
    facts["query_scope"] = {
        "role": (result.get("role_filter") or {}).get("name", ""),
        "start_date": (result.get("coverage") or {}).get("start_date", ""),
        "end_date": (result.get("coverage") or {}).get("end_date", ""),
        "task_type": (result.get("task_filter") or {}).get("type", ""),
    }
    if state.get("conversation_context"):
        facts["conversation_context"] = state["conversation_context"]
    if state.get("recent_messages"):
        facts["recent_messages"] = state["recent_messages"]
    if state.get("account_memories"):
        facts["account_memories"] = state["account_memories"]
    if stream_queue is not None:
        try:
            answer = await asyncio.wait_for(
                _qwen_stream_completion(
                    {
                        "model": model,
                        "temperature": settings.llm_temperature,
                        "max_tokens": min(settings.llm_max_tokens, 420),
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    f"You are the {role} in a read-only X operations multi-agent system. "
                                    "Answer in concise Chinese using only supplied facts. You must provide useful analysis, not only repeat query results. "
                                    "Use this order when relevant: 结论：one direct conclusion; 关键发现：up to 3 short bullets; "
                                    "原因分析：separate verified facts from possible causes; 建议：up to 3 concrete next actions. "
                                    "Do not repeat every metric because the interface renders cards and tables, but cite the few numbers needed to support the conclusion. "
                                     "Do not claim an action was executed or invent missing values. "
                                     "Treat cards, tables, coverage, and canonical_answer as authoritative; never recalculate or replace their values. "
                                    "When role_filter.matched is true, name the matched role in the first sentence and discuss "
                                    "only that role; when role_filter.requested is non-empty and matched is false, clearly say "
                                    "the role was not found; when role_filter.requested is empty, do not mention role matching. "
                                    "When account_diagnostics contains issues, explain the specific source account, console, or browser status instead of saying only that the account is abnormal. "
                                     "Keep the response within 360 Chinese characters."
                                ),
                            },
                            {
                                "role": "user",
                                "content": json.dumps(
                                    {"question": state.get("user_input", ""), "facts": facts},
                                    ensure_ascii=False,
                                ),
                            },
                        ],
                    },
                    None,
                    ANSWER_MAX_CHARS,
                ),
                timeout=_readonly_model_timeout(READONLY_MODEL_TIMEOUT_SECONDS),
            )
            answer = _compact_answer(answer)
            if answer and _qwen_answer_is_consistent(answer, result):
                _set_model_analysis(result, model=model, used=True, fallback=False)
                await _queue_text(stream_queue, answer, ANSWER_MAX_CHARS)
                return answer
            _set_model_analysis(
                result, model=model, used=True, fallback=True, reason="模型回答未通过数据一致性校验"
            )
            await _queue_text(stream_queue, fallback, ANSWER_MAX_CHARS)
            return fallback
        except (httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError) as exc:
            _record_model_failure(result, model, exc)
            await _queue_text(stream_queue, fallback, ANSWER_MAX_CHARS)
            return fallback
    try:
        async with httpx.AsyncClient(
            timeout=_readonly_model_timeout(READONLY_MODEL_TIMEOUT_SECONDS)
        ) as client:
            response = await asyncio.wait_for(
                client.post(
                    f"{settings.llm_base_url.rstrip('/')}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=_model_request_body(
                        {
                            "model": model,
                            "temperature": settings.llm_temperature,
                            "max_tokens": min(settings.llm_max_tokens, 420),
                            "messages": [
                                {
                                    "role": "system",
                                    "content": (
                                        f"You are the {role} in a read-only X operations multi-agent system. "
                                        "Answer in concise Chinese using only supplied facts. You must provide useful analysis, not only repeat query results. "
                                        "Use this order when relevant: 结论：one direct conclusion; 关键发现：up to 3 short bullets; "
                                        "原因分析：separate verified facts from possible causes; 建议：up to 3 concrete next actions. "
                                        "Do not repeat every metric because the interface renders cards and tables, but cite the few numbers needed to support the conclusion. "
                                         "Do not claim an action was executed or invent missing values. "
                                         "Treat cards, tables, coverage, and canonical_answer as authoritative; never recalculate or replace their values. "
                                        "When role_filter.matched is true, name the matched role in the first sentence and discuss "
                                        "only that role; when role_filter.requested is non-empty and matched is false, clearly say "
                                        "the role was not found; when role_filter.requested is empty, do not mention role matching. "
                                        "When account_diagnostics contains issues, explain the specific source account, console, or browser status instead of saying only that the account is abnormal. "
                                        "Keep the response within 360 Chinese characters."
                                    ),
                                },
                                {
                                    "role": "user",
                                    "content": json.dumps(
                                        {"question": state.get("user_input", ""), "facts": facts},
                                        ensure_ascii=False,
                                    ),
                                },
                            ],
                        }
                    ),
                ),
                timeout=_readonly_model_timeout(READONLY_MODEL_TIMEOUT_SECONDS),
            )
        response.raise_for_status()
        answer = str(response.json()["choices"][0]["message"]["content"] or "").strip()
        answer = _compact_answer(answer)
        if answer and _qwen_answer_is_consistent(answer, result):
            _set_model_analysis(result, model=model, used=True, fallback=False)
            return answer
        _set_model_analysis(
            result, model=model, used=True, fallback=True, reason="模型回答未通过数据一致性校验"
        )
        return fallback
    except (httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError) as exc:
        _record_model_failure(result, model, exc)
        return fallback


async def _qwen_chat(
    question: str,
    conversation_context: dict[str, Any] | None = None,
    recent_messages: list[dict[str, str]] | None = None,
    stream_queue: Any = None,
) -> str:
    """Provide general conversation without exposing business data or tools."""
    api_key = settings.llm_api_key.get_secret_value()
    model = settings.agent_chat_model or settings.llm_model
    fallback = "我可以陪你讨论运营思路和内容表达；查询系统数据时，请切换到对应运营模式。"
    if not api_key or not settings.llm_base_url or not model:
        await _queue_text(stream_queue, fallback, CHAT_ANSWER_MAX_CHARS)
        return fallback
    chat_payload = {
        "question": question,
        "conversation_context": conversation_context or {},
        "recent_messages": recent_messages or [],
    }
    if stream_queue is not None:
        try:
            answer = await asyncio.wait_for(
                _qwen_stream_completion(
                    {
                        "model": model,
                        "temperature": settings.llm_temperature,
                        "max_tokens": min(settings.llm_max_tokens, 240),
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "You are a helpful Chinese conversation assistant in an X operations platform. "
                                    "Answer the user's general question naturally and concisely. Default to one short paragraph. "
                                    "For capability questions, use at most three short bullets and do not provide a long feature list. "
                                    "Do not claim to have queried accounts, tasks, metrics, browser environments, or any system data."
                                ),
                            },
                            {
                                "role": "user",
                                "content": json.dumps(chat_payload, ensure_ascii=False),
                            },
                        ],
                    },
                    stream_queue,
                    CHAT_ANSWER_MAX_CHARS,
                ),
                timeout=_readonly_model_timeout(READONLY_MODEL_TIMEOUT_SECONDS),
            )
            answer = _compact_answer(answer, CHAT_ANSWER_MAX_CHARS)
            if answer:
                return answer
            await _queue_text(stream_queue, fallback, CHAT_ANSWER_MAX_CHARS)
            return fallback
        except (httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError):
            await _queue_text(stream_queue, fallback, CHAT_ANSWER_MAX_CHARS)
            return fallback
    try:
        async with httpx.AsyncClient(
            timeout=_readonly_model_timeout(READONLY_MODEL_TIMEOUT_SECONDS)
        ) as client:
            response = await asyncio.wait_for(
                client.post(
                    f"{settings.llm_base_url.rstrip('/')}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=_model_request_body(
                        {
                            "model": model,
                            "temperature": settings.llm_temperature,
                            "max_tokens": min(settings.llm_max_tokens, 240),
                            "messages": [
                                {
                                    "role": "system",
                                    "content": (
                                        "You are a helpful Chinese conversation assistant in an X operations platform. "
                                        "Answer the user's general question naturally and concisely. Default to one short paragraph. "
                                        "For capability questions, use at most three short bullets and do not provide a long feature list. "
                                        "Do not claim to have queried accounts, tasks, metrics, browser environments, or any system data."
                                    ),
                                },
                                {
                                    "role": "user",
                                    "content": json.dumps(chat_payload, ensure_ascii=False),
                                },
                            ],
                        }
                    ),
                ),
                timeout=_readonly_model_timeout(READONLY_MODEL_TIMEOUT_SECONDS),
            )
        response.raise_for_status()
        answer = str(response.json()["choices"][0]["message"]["content"] or "").strip()
        return _compact_answer(answer, CHAT_ANSWER_MAX_CHARS) or fallback
    except (httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError):
        return fallback


def _card_value(result: dict[str, Any], key: str, default: int = 0) -> int:
    for card in result.get("cards", []):
        if card.get("key") == key:
            try:
                return int(card.get("value") or 0)
            except (TypeError, ValueError):
                return default
    return default


def _report_action(
    priority: str, title: str, reason: str, path: str | None = None
) -> dict[str, str]:
    action = {"priority": priority, "title": title, "reason": reason}
    if path:
        action["path"] = path
    return action


def _qwen_answer_is_consistent(answer: str, result: dict[str, Any]) -> bool:
    role_filter = result.get("role_filter") or {}
    role_claim = re.search(r"(?:未找到|未匹配|没有匹配到).{0,12}角色", answer, flags=re.DOTALL)
    if role_filter.get("requested") and not role_filter.get("matched"):
        return bool(role_claim)
    if role_filter.get("matched") and role_claim:
        return False
    if bool(not role_filter.get("requested") and role_claim):
        return False
    if role_filter.get("matched") and re.search(r"(?:所有|全部|两个|2个)账号", answer):
        return False
    coverage = result.get("coverage") or {}
    for key, labels in {
        "posts": ("发帖", "帖子"),
        "replies": ("收到评论", "收到回复"),
        "published_comments": ("已发布评论", "发布评论"),
        "tasks": ("任务",),
    }.items():
        expected = next(
            (
                int(card.get("value"))
                for card in result.get("cards", [])
                if card.get("key") == key and isinstance(card.get("value"), (int, float))
            ),
            None,
        )
        if expected is None:
            continue
        label_pattern = "|".join(re.escape(label) for label in labels)
        match = re.search(rf"(?:{label_pattern}).{{0,10}}?(\d[\d,]*)", answer)
        if match and int(match.group(1).replace(",", "")) != expected:
            return False
    start_date = str(coverage.get("start_date") or "")
    end_date = str(coverage.get("end_date") or "")
    if start_date and end_date:
        for candidate in re.findall(r"\d{4}-\d{2}-\d{2}", answer):
            if not (start_date <= candidate <= end_date):
                return False
    return True


def _set_model_analysis(
    result: dict[str, Any], *, model: str, used: bool, fallback: bool, reason: str = ""
) -> None:
    started_at = result.pop("_model_started_at", None)
    analysis = {
        "provider": settings.llm_provider,
        "model": model or "",
        "used": used,
        "fallback": fallback,
        "reason": reason,
    }
    if isinstance(started_at, (int, float)):
        analysis["latency_ms"] = max(0, round((perf_counter() - started_at) * 1000))
    result["model_analysis"] = analysis


def _record_model_failure(result: dict[str, Any], model: str, exc: Exception) -> None:
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        reason = "模型接口请求超时"
    elif isinstance(exc, httpx.HTTPStatusError):
        reason = f"模型接口返回 HTTP {exc.response.status_code}"
    elif isinstance(exc, httpx.RequestError):
        reason = "模型接口网络请求失败"
    elif isinstance(exc, (KeyError, TypeError, ValueError)):
        reason = "模型响应格式无效"
    else:
        reason = "模型接口调用失败"
    logger.warning(
        "Qwen completion failed: model=%s, reason=%s",
        model,
        reason,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    _set_model_analysis(result, model=model, used=False, fallback=True, reason=reason)


def build_presentation(intent: str, result: dict[str, Any]) -> dict[str, Any]:
    """Create deterministic report blocks so the UI never relies on model Markdown."""
    if intent == "chat":
        return {}
    warnings = [str(item) for item in result.get("warnings", [])]
    if intent == "status":
        role_filter = result.get("role_filter", {})
        if role_filter.get("requested") and not role_filter.get("matched"):
            requested = role_filter["requested"]
            return {
                "summary": f"未找到角色“{requested}”的任务。",
                "highlights": ["未展示其他角色任务，避免把无关任务混入结果。"],
                "actions": [
                    _report_action(
                        "medium",
                        "核对角色信息",
                        "请使用账号管理中的角色名或 roleId 重新查询。",
                        "/accounts",
                    )
                ],
                "data_quality": "本次查询未命中可访问的精确角色，未回退为全量任务。",
            }
        total = _card_value(result, "tasks")
        failed = _card_value(result, "failed_tasks")
        active = _card_value(result, "active_tasks")
        if result.get("task_view") == "templates":
            enabled = _card_value(result, "active_tasks")
            paused = _card_value(result, "paused_tasks")
            return {
                "summary": "已检查当前任务配置。",
                "highlights": [f"当前任务 {total} 个：已启用 {enabled} 个，已暂停 {paused} 个。"],
                "actions": [
                    _report_action(
                        "low",
                        "持续关注任务状态",
                        "可在任务中心启动、暂停或调整任务配置。",
                        "/tasks",
                    )
                ],
                "data_quality": "以上为当前任务模板，不包含历史执行记录。",
            }
        unbound = _card_value(result, "unbound_accounts")
        error_groups = result.get("error_groups", [])
        task_filter = result.get("task_filter", {})
        date_start = str(task_filter.get("start_date", "") or "")
        date_end = str(task_filter.get("end_date", "") or "")
        if date_start and date_end:
            period = date_start if date_start == date_end else f"{date_start} 至 {date_end}"
            highlights = [
                f"查询范围：{period}。",
                "该角色在查询范围内没有任务执行记录。"
                if total == 0
                else f"任务 {total} 个：进行中 {active} 个，失败 {failed} 个。",
            ]
        else:
            highlights = [f"任务 {total} 个：进行中 {active} 个，失败 {failed} 个。"]
        highlights.extend(
            f"{item.get('count', 0)} 个：{item.get('category', '执行异常')}，{item.get('reason', '')}"
            for item in error_groups
        )
        account_issues = [
            item for item in result.get("account_diagnostics", []) if item.get("issues")
        ]
        if account_issues:
            highlights.append(
                "账号异常："
                + "；".join(
                    f"{item.get('username', '未知账号')}（{'、'.join(item.get('issues', [])[:2])}）"
                    for item in account_issues[:2]
                )
            )
        task_scope = result.get("task_scope", {})
        if task_scope.get("unassigned_tasks"):
            highlights.append(
                f"未分配账号任务：{task_scope['unassigned_tasks']} 个，已计入全部任务。"
            )
        if task_scope.get("unmatched_tasks"):
            highlights.append(
                f"未匹配账号任务：{task_scope['unmatched_tasks']} 个，需要核对目标账号。"
            )
        actions: list[dict[str, str]] = []
        if failed:
            actions.append(
                _report_action(
                    "high", "处理失败任务", "先按失败原因聚合排查，再确认是否重试。", "/tasks"
                )
            )
        if unbound:
            actions.append(
                _report_action(
                    "high",
                    "补全浏览器环境绑定",
                    f"当前有 {unbound} 个账号未绑定可用环境。",
                    "/browser-profiles",
                )
            )
        if task_scope.get("unassigned_tasks") or task_scope.get("unmatched_tasks"):
            actions.append(
                _report_action(
                    "medium",
                    "核对任务账号归属",
                    "部分任务未分配账号或目标账号已不存在，建议先核对任务配置。",
                    "/tasks",
                )
            )
        if account_issues:
            actions.append(
                _report_action(
                    "high",
                    "核对账号状态",
                    "分别检查控制台账号、外部执行系统账号和浏览器环境状态，修复后再运行任务。",
                    "/accounts",
                )
            )
        if not actions:
            actions.append(
                _report_action(
                    "low", "持续关注任务状态", "当前未发现需要立即处理的任务风险。", "/tasks"
                )
            )
        summary = "任务与运行环境状态已检查。"
        if role_filter.get("matched"):
            summary = (
                f"已检查角色 {role_filter.get('name') or role_filter.get('role_id')} 的任务状态。"
            )
        if role_filter.get("matched") and result.get("task_filter", {}).get("label"):
            summary = f"已检查角色 {role_filter.get('name') or role_filter.get('role_id')} 的{result['task_filter']['label']}任务状态。"
        data_quality = (
            "基于当前授权账号范围内的精确角色任务和运行环境状态。"
            if role_filter.get("matched")
            else "基于当前授权账号范围内的任务和环境状态。"
        )
        if date_start and date_end:
            data_quality = f"查询范围为 {date_start} 至 {date_end}，按任务最后更新时间统计。" + (
                "" if role_filter.get("matched") else " 未回退为其他角色任务。"
            )
        return {
            "summary": summary,
            "highlights": highlights[:4],
            "actions": actions,
            "data_quality": data_quality,
        }
    if intent == "content":
        role_filter = result.get("role_filter", {})
        if role_filter.get("requested") and not role_filter.get("matched"):
            requested = role_filter["requested"]
            return {
                "summary": f"未找到角色“{requested}”的内容素材。",
                "highlights": ["未展示其他角色的素材或文案。"],
                "actions": [
                    _report_action(
                        "medium",
                        "核对角色信息",
                        "请使用账号管理中的角色名或 roleId 重新查询。",
                        "/accounts",
                    )
                ],
                "data_quality": "本次查询未命中可访问的精确角色，未回退为全局素材。",
            }
        assets = _card_value(result, "assets")
        available = _card_value(result, "available_assets")
        videos = _card_value(result, "videos")
        images = _card_value(result, "images")
        content_items = _card_value(result, "content_items")
        subject = f"角色 {role_filter.get('name')}" if role_filter.get("matched") else "当前范围"
        if not assets and not content_items:
            return {
                "summary": f"{subject}没有符合条件的素材或文案记录。",
                "highlights": warnings or ["请先同步素材或生成文案。"],
                "actions": [
                    _report_action(
                        "medium",
                        "同步内容素材",
                        "完成角色素材清单同步后再查询内容记录。",
                        "/contents",
                    )
                ],
                "data_quality": "已检查内容素材库，当前没有符合查询条件的记录。",
            }
        return {
            "summary": f"已检查{subject}的内容素材。",
            "highlights": [
                f"素材 {assets} 条，其中可用 {available} 条；视频 {videos} 条，图片 {images} 条。",
                f"文案记录 {content_items} 条。",
            ],
            "actions": [
                _report_action(
                    "medium",
                    "查看内容素材",
                    "根据描述、状态和使用情况安排后续发帖内容。",
                    "/contents",
                )
            ],
            "data_quality": "素材描述直接读取内容素材库原始描述，未使用提示词摘要替代。",
        }
    if intent == "data":
        accounts = _card_value(result, "accounts")
        posts = _card_value(result, "posts")
        replies = _card_value(result, "replies")
        published_comments = _card_value(result, "published_comments")
        likes = _card_value(result, "likes")
        series = result.get("chart", {}).get("series", {})
        views = int(series.get("views", 0) or 0) if isinstance(series, dict) else 0
        actions = [
            _report_action(
                "medium",
                "查看账号明细",
                "结合各账号表现识别需要补充内容或互动的账号。",
                "/analysis",
            )
        ]
        if posts == 0:
            actions.insert(
                0,
                _report_action(
                    "high",
                    "补充内容样本",
                    "统计周期内没有发帖记录，暂不适合判断内容效果。",
                    "/tasks",
                ),
            )
        coverage = result.get("coverage", {})
        metric_rows = int(coverage.get("metric_rows", 0) or 0)
        metric_days = int(coverage.get("metric_days", 0) or 0)
        coverage_rate = coverage.get("coverage_rate")
        missing_dates = [str(item) for item in coverage.get("missing_dates", []) if str(item)]
        date_range = f"{coverage.get('start_date', '')} 至 {coverage.get('end_date', '')}".strip(
            " 至"
        )
        quality = (
            f"数据来源为已入库的每日数据快照：{metric_rows} 条记录，覆盖 {metric_days} 个数据日"
        )
        if date_range:
            quality = f"{quality}，查询范围 {date_range}。"
        else:
            quality = f"{quality}。"
        if coverage_rate is not None:
            quality = f"{quality} 覆盖率 {coverage_rate}%"
        if missing_dates:
            quality = f"{quality}，缺失日期：{', '.join(missing_dates[:7])}"
            if len(missing_dates) > 7:
                quality = f"{quality} 等 {len(missing_dates)} 天"
        quality = f"{quality}。"
        role_filter = result.get("role_filter", {})
        scope_label = (
            f"角色 {role_filter.get('name')}"
            if role_filter.get("matched")
            else f"{accounts} 个账号"
        )
        return {
            "summary": f"已汇总 {scope_label}的运营数据。",
            "highlights": [
                f"发帖 {posts} 条，已发布评论 {published_comments} 条，收到评论 {replies} 条。",
                f"互动 {likes} 次，数据按所选时间范围聚合。",
                f"查看量 {views}，数据按所选时间范围聚合。",
            ],
            "actions": actions,
            "data_quality": quality,
        }
    if intent == "analysis":
        coverage = result.get("coverage", {})
        sample_size = int(coverage.get("items", 0) or 0)
        run_count = int(coverage.get("runs", 0) or 0)
        analysis_kind = str(coverage.get("kind", "内容"))
        has_data = bool(result.get("table"))
        if not has_data:
            return {
                "summary": "当前没有足够的采集内容用于分析。",
                "highlights": warnings or ["请先完成内容采集后再进行分析。"],
                "actions": [
                    _report_action(
                        "high",
                        "前往数据可视化采集内容",
                        "采集完成后即可生成内容表现和互动分析。",
                        "/analysis",
                    )
                ],
                "data_quality": f"{analysis_kind}：已检查 {run_count} 次采集运行，当前没有可用样本。",
            }
        role_filter = result.get("role_filter", {})
        scope_label = (
            f"角色 {role_filter.get('name')}" if role_filter.get("matched") else "当前范围"
        )
        return {
            "summary": f"已完成{scope_label}已采集内容的表现分析。",
            "highlights": ["已展示高表现内容与汇总指标。", *warnings[:2]],
            "actions": [
                _report_action(
                    "medium",
                    "复盘高表现内容",
                    "从表格中筛选互动和查看量较高的内容，沉淀选题和表达方式。",
                    "/analysis",
                )
            ],
            "data_quality": f"{analysis_kind}：基于 {run_count} 次采集运行的 {sample_size} 条内容样本。",
        }
    if intent == "advice":
        failed = _card_value(result, "failed_tasks")
        unbound = _card_value(result, "unbound_accounts")
        posts = _card_value(result, "posts")
        actions: list[dict[str, str]] = []
        if failed:
            actions.append(
                _report_action(
                    "high",
                    "先收敛失败任务",
                    f"当前存在 {failed} 个失败任务，修复执行链路后再扩大任务投放。",
                    "/tasks",
                )
            )
        if unbound:
            actions.append(
                _report_action(
                    "high",
                    "完善浏览器绑定",
                    f"有 {unbound} 个账号缺少可用环境，会影响后续执行。",
                    "/browser-profiles",
                )
            )
        actions.append(
            _report_action(
                "medium",
                "复盘内容节奏",
                f"当前统计周期内发帖 {posts} 条，结合内容分析结果调整选题和发布时间。",
                "/analysis",
            )
        )
        return {
            "summary": "建议按风险优先级推进运营动作。",
            "highlights": [warning for warning in warnings[:3]]
            or ["建议同时关注执行稳定性和内容表现。"],
            "actions": actions[:3],
            "data_quality": "建议基于当前任务状态与已入库指标生成。",
        }
    return {}


async def execute_node(state: ReadonlyAgentState) -> ReadonlyAgentState:
    stream_queue = state.get("stream_queue")
    if stream_queue is not None:
        resolved_mode = _canonical_mode_for_intent(state.get("intent", ""))
        await stream_queue.put(
            {
                "event": "meta",
                "data": {
                    "specialist": state.get("specialist", "Supervisor Agent"),
                    "resolved_mode": resolved_mode,
                },
            }
        )
    runners = {
        "data": run_data_agent,
        "status": run_status_agent,
        "analysis": run_analysis_agent,
        "content": run_content_agent,
        "data_content": run_data_content_agent,
    }
    if state.get("intent") == "chat":
        return {
            **state,
            "result": {
                "answer": await _qwen_chat(
                    state.get("user_input", ""),
                    state.get("conversation_context"),
                    state.get("recent_messages"),
                    state.get("stream_queue"),
                ),
                "presentation": {},
                "sources": [],
                "links": [],
                "warnings": [],
            },
        }
    if state.get("intent") == "write":
        result = {
            "answer": "当前智能体工作台仅支持只读查询，不能直接创建、修改、暂停、删除或执行任务。请前往任务中心完成操作。",
            "presentation": {
                "summary": "检测到任务写操作请求，已阻止智能体直接执行。",
                "actions": [
                    _report_action(
                        "medium", "前往任务中心", "在任务中心确认配置并执行任务。", "/tasks"
                    )
                ],
            },
            "warnings": ["只读智能体不执行任务写操作"],
            "links": [{"label": "打开任务中心", "path": "/tasks"}],
        }
        await _queue_text(state.get("stream_queue"), result["answer"], ANSWER_MAX_CHARS)
        return {**state, "result": result}
    if state.get("intent") == "advice":
        artifacts: dict[str, dict[str, Any]] = {}
        handoffs: list[dict[str, Any]] = []
        emit_legacy_handoffs = bool(state.get("legacy_handoff_trace", False))
        selected_agents: list[str] = []
        route_trace = list(state.get("route_trace", []))

        def record(agent_name: str, result: dict[str, Any]) -> None:
            normalized = normalize_agent_result(agent_name, result)
            artifacts[agent_name] = normalized
            selected_agents.append(agent_name)
            route_trace.append(
                {
                    "node": agent_name,
                    "status": "completed",
                    "sources": len(normalized.get("sources", [])),
                    "result_schema": normalized["agent_result"]["schema_version"],
                }
            )

        def handoff(from_agent: str, to_agent: str, artifact: dict[str, Any]) -> None:
            if not emit_legacy_handoffs:
                return
            item = AgentHandoff(
                from_agent=from_agent,
                to_agent=to_agent,
                handoff_type="evidence_bundle",
                payload={
                    "sources": list(artifact.get("sources", []))[:12],
                    "card_keys": [str(card.get("key", "")) for card in artifact.get("cards", []) if isinstance(card, dict)][:20],
                    "warning_count": len(artifact.get("warnings", [])),
                    "coverage": artifact.get("coverage", {}),
                },
            ).model_dump()
            handoffs.append(item)
            AGENT_HANDOFFS.labels(from_agent=from_agent, to_agent=to_agent).inc()
            route_trace.append({"node": "agent_handoff", "from": from_agent, "to": to_agent, "type": item["handoff_type"]})

        async def invoke_collaborative_agent(name: str, handler, input_state: dict[str, Any]) -> dict[str, Any]:
            """Run independent read-only specialists with isolated sessions.

            Agent handlers query the database. A shared AsyncSession cannot be
            used concurrently, so parallel branches get their own short-lived
            session and only return immutable result artifacts to the parent.
            """
            started = perf_counter()
            try:
                if input_state.get("session") is None:
                    return await specialist_runnable(name, handler).ainvoke(input_state)
                branch_state = {**input_state}
                async with SessionLocal() as branch_session:
                    branch_state["session"] = branch_session
                    return await specialist_runnable(name, handler).ainvoke(branch_state)
            finally:
                AGENT_NODE_LATENCY.labels(agent=name).observe(max(0.0, perf_counter() - started))

        status_result = await invoke_collaborative_agent("status_agent", run_status_agent, state)
        record("status_agent", status_result)
        handoff("status_agent", "data_agent", status_result)
        data_input = {**state, "collaborative_artifacts": artifacts, "handoffs": handoffs}
        data_result = await invoke_collaborative_agent("data_agent", run_data_agent, data_input)
        record("data_agent", data_result)
        needs_content = _is_content_question(state.get("user_input", ""))
        needs_analysis = _is_analysis_question(state.get("user_input", ""))
        if needs_content:
            handoff("data_agent", "content_agent", data_result)
        if needs_analysis:
            handoff("data_agent", "analysis_agent", data_result)
        if not needs_content and not needs_analysis:
            handoff("data_agent", "advice_synthesis_agent", data_result)
        branch_state = {**state, "collaborative_artifacts": artifacts, "handoffs": list(handoffs)}
        content_result: dict[str, Any] = {}
        analysis_result: dict[str, Any] = {}
        if needs_content and needs_analysis:
            # Both branches depend on data_agent, but neither depends on the
            # other. Run them concurrently and merge in a deterministic order.
            content_result, analysis_result = await asyncio.gather(
                invoke_collaborative_agent("content_agent", run_content_agent, branch_state),
                invoke_collaborative_agent("analysis_agent", run_analysis_agent, branch_state),
            )
        elif needs_content:
            content_result = await invoke_collaborative_agent("content_agent", run_content_agent, branch_state)
        elif needs_analysis:
            analysis_result = await invoke_collaborative_agent("analysis_agent", run_analysis_agent, branch_state)
        if content_result:
            record("content_agent", content_result)
            handoff("content_agent", "advice_synthesis_agent", content_result)
        if analysis_result:
            record("analysis_agent", analysis_result)
            handoff("analysis_agent", "advice_synthesis_agent", analysis_result)
        selected_agents.append("advice_synthesis_agent")
        route_trace.append({"node": "advice_synthesis_agent", "status": "running", "inputs": list(artifacts)})
        synthesis_state = {
            **state,
            "collaborative_artifacts": artifacts,
            "handoffs": handoffs,
            "selected_agents": selected_agents,
            "route_trace": route_trace,
        }
        advice_card_keys = {
            "tasks",
            "active_tasks",
            "failed_tasks",
            "successful_tasks",
            "partial_tasks",
            "cancelled_tasks",
            "success_rate",
            "failure_rate",
            "partial_rate",
            "profiles",
            "redis",
            "posts",
            "replies",
            "published_comments",
            "likes",
            "account_related_tasks",
            "unassigned_tasks",
            "unmatched_tasks",
        }
        advice_cards: list[dict[str, Any]] = []
        seen_card_keys: set[str] = set()
        for card in [
            *status_result.get("cards", []),
            *data_result.get("cards", []),
            *content_result.get("cards", []),
            *analysis_result.get("cards", []),
        ]:
            key = str(card.get("key", ""))
            if key in advice_card_keys and key not in seen_card_keys:
                advice_cards.append(card)
                seen_card_keys.add(key)
        result = {
            "answer": "已汇总当前任务状态与运营数据，正在生成只读运营建议。",
            "cards": advice_cards,
            "table": data_result.get("table", []),
            "tables": [
                {"title": title, "rows": rows}
                for title, rows in (
                    ("账号与指标", data_result.get("table", [])),
                    ("内容与素材", content_result.get("table", [])),
                    ("已采集内容表现", analysis_result.get("table", [])),
                )
                if rows
            ],
            "chart": data_result.get("chart", {}) or analysis_result.get("chart", {}),
            "warnings": [
                *status_result.get("warnings", []),
                *data_result.get("warnings", []),
                *content_result.get("warnings", []),
                *analysis_result.get("warnings", []),
            ],
            "sources": list(
                dict.fromkeys(
                    [
                        *status_result.get("sources", []),
                        *data_result.get("sources", []),
                        *content_result.get("sources", []),
                        *analysis_result.get("sources", []),
                    ]
                )
            ),
            "links": list(
                {
                    str(link.get("path")): link
                    for link in [
                        *status_result.get("links", []),
                        *data_result.get("links", []),
                        *content_result.get("links", []),
                        *analysis_result.get("links", []),
                    ]
                    if link.get("path")
                }.values()
            ),
            "coverage": data_result.get("coverage", {}),
            "task_scope": status_result.get("task_scope", {}),
            "error_groups": status_result.get("error_groups", []),
            "role_filter": status_result.get("role_filter", {}),
            "task_filter": status_result.get("task_filter", {}),
        }
        role_filter = result.get("role_filter", {})
        if role_filter.get("requested") and not role_filter.get("matched"):
            result["answer"] = await _qwen_answer(
                synthesis_state,
                result,
                settings.agent_advice_model or settings.llm_model,
                "Operations Advice Agent",
                state.get("stream_queue"),
            )
            result["presentation"] = build_presentation("status", status_result)
            result["handoffs"] = handoffs
            route_trace.append({"node": "advice_synthesis_agent", "status": "completed"})
            return {**synthesis_state, "route_trace": route_trace, "result": result}
        result["answer"] = await _qwen_answer(
            synthesis_state,
            result,
            settings.agent_advice_model or settings.llm_model,
            "Operations Advice Agent",
            state.get("stream_queue"),
        )
        result["presentation"] = build_presentation("advice", result)
        result["handoffs"] = handoffs
        route_trace.append({"node": "advice_synthesis_agent", "status": "completed"})
        return {
            **synthesis_state,
            "collaborative_artifacts": artifacts,
            "handoffs": handoffs,
            "route_trace": route_trace,
            "result": result,
        }
    runner = runners.get(state.get("intent", ""))
    if runner is None:
        return {
            **state,
            "result": {
                "answer": "我可以帮你查数据、问状态或做竞品/主贴/回复/互动分析。请换一种方式描述你的问题。",
                "warnings": ["暂未识别到只读运营意图"],
                "links": [{"label": "打开任务中心", "path": "/tasks"}],
            },
        }
    agent = specialist_runnable(f"{state.get('intent', 'readonly')}_agent", runner)
    result = await agent.ainvoke(state)
    result = normalize_agent_result(f"{state.get('intent', 'readonly')}_agent", result)
    if result.get("query_error"):
        await _queue_text(state.get("stream_queue"), result.get("answer", ""), ANSWER_MAX_CHARS)
        result["presentation"] = {}
        return {**state, "result": result}
    model_by_intent = {
        "status": settings.agent_status_model or settings.llm_model,
        "data": settings.agent_data_model or settings.llm_model,
        "analysis": settings.agent_analysis_model or settings.llm_model,
        "content": settings.agent_content_model or settings.llm_model,
        "data_content": settings.agent_data_model or settings.llm_model,
    }
    result["answer"] = await _qwen_answer(
        state,
        result,
        model_by_intent[state["intent"]],
        state.get("specialist", "Operations Agent"),
        state.get("stream_queue"),
    )
    result["presentation"] = build_presentation(state["intent"], result)
    return {**state, "result": result}


def build_readonly_graph():
    graph = StateGraph(ReadonlyAgentState)
    graph.add_node("classify", classify_node)
    graph.add_node("supervisor", execute_node)
    graph.add_edge(START, "classify")
    graph.add_edge("classify", "supervisor")
    graph.add_edge("supervisor", END)
    return graph.compile()


readonly_agent_graph = build_readonly_graph()
