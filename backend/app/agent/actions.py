"""Action Agent: natural-language task drafts that never execute directly.

Design contract (方案生成 → 环境准备 → 用户确认 → 任务执行):

- The model only extracts intent and free-text slots (task type, role name,
  schedule wording). Role IDs, account IDs, Profile IDs, permissions, and
  timezones are always resolved by the backend against the database.
- ``create_draft`` produces a plan draft with a ``plan_hash``; only the
  confirm endpoint may turn a draft into a real Task/TaskTemplate.
- The draft can optionally run the browser environment preflight, which only
  opens a BitBrowser Profile and never performs an outbound action.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.model import ModelClientError, get_structured_model_client
from app.core.permissions import accessible_account_ids
from app.models import BrowserProfile, ManagedRole, User, XAccount
from app.schemas import AgentExecutionPlan
from app.services.role_region import normalize_role_region

ACTION_CREATE_TASK = "create_task"
ACTION_PAUSE_TASK = "pause_task"
ACTION_RESUME_TASK = "resume_task"
ACTION_INSPECT = "inspect"
SUPPORTED_ACTIONS = {ACTION_CREATE_TASK, ACTION_PAUSE_TASK, ACTION_RESUME_TASK, ACTION_INSPECT}

# The task types an operator can create from natural language; they match the
# manual task center and the worker's registered tools.
SUPPORTED_TASK_TYPES = frozenset({"x.post.publish", "x.reply.draft", "x.reply.publish", "x.engagement.run"})

PLAN_VERSION = 2

ROLE_NOT_FOUND = "ROLE_NOT_FOUND"
ROLE_AMBIGUOUS = "ROLE_AMBIGUOUS"
TASK_TYPE_UNSUPPORTED = "TASK_TYPE_UNSUPPORTED"
TIME_MISSING = "TIME_MISSING"
TIMEZONE_MISSING = "TIMEZONE_MISSING"

REGION_TIMEZONES = {
    "US": "America/New_York",
    "JP": "Asia/Tokyo",
}

# Explicit user timezone wording beats the role region.
TIMEZONE_HINTS = {
    "北京时间": "Asia/Shanghai",
    "北京": "Asia/Shanghai",
    "中国": "Asia/Shanghai",
    "上海": "Asia/Shanghai",
    "东京": "Asia/Tokyo",
    "日本时间": "Asia/Tokyo",
    "纽约": "America/New_York",
    "美东": "America/New_York",
    "美西": "America/Los_Angeles",
    "洛杉矶": "America/Los_Angeles",
    "utc": "UTC",
}
REGION_HINTS = {
    "美国": "US",
    "美区": "US",
    "日本": "JP",
    "日区": "JP",
}

WEEKDAY_NAMES = {
    "一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
}

_CHINESE_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12, "半": 30}


def _safe_zone(timezone_name: str) -> ZoneInfo | None:
    name = str(timezone_name or "").strip()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return None


class ActionDraft(BaseModel):
    """Free-text extraction result; every field needs backend resolution."""

    action: str = Field(default="", max_length=40)
    task_type: str = Field(default="", max_length=64)
    role_name: str = Field(default="", max_length=160)
    schedule_type: str = Field(default="", max_length=16)
    local_time: str = Field(default="", max_length=5)
    weekday: int | None = None
    interval_minutes: int | None = None
    media_type: str = Field(default="", max_length=16)
    explicit_timezone: str = Field(default="", max_length=64)
    region_hint: str = Field(default="", max_length=8)
    task_reference: str = Field(default="", max_length=160)
    parser: str = Field(default="rules", max_length=16)


class ActionResolution(BaseModel):
    """Backend-resolved bindings attached to a draft before confirmation."""

    role_id: str = ""
    role_external_id: str = ""
    role_name: str = ""
    account_id: str = ""
    account_username: str = ""
    profile_id: str = ""
    browser_profile_row_id: str = ""
    region: str = ""
    timezone: str = ""
    error_code: str = ""
    message: str = ""
    candidates: list[dict[str, str]] = Field(default_factory=list)


def _normalize_time(value: str) -> str:
    match = re.search(r"(\d{1,2}):(\d{1,2})", str(value or ""))
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
    return ""


def _parse_chinese_clock(text: str) -> tuple[str, str]:
    """Extract HH:MM and a timezone hint from Chinese time wording."""
    explicit_tz = ""
    for hint, zone in TIMEZONE_HINTS.items():
        if hint in text.lower() or hint in text:
            explicit_tz = zone
            break

    # 12-hour wording with a day period first: "晚上10点" "下午三点半" "凌晨2点".
    # It must run before the 24-hour branch, or "晚上10点" parses as 10:00.
    match = re.search(r"(凌晨|早上|上午|中午|下午|傍晚|晚上)\s*([一二两三四五六七八九十十一十二]|\d{1,2})\s*点\s*([一二两三四五六七八九十]半)?", text)
    if match:
        period = match.group(1)
        numeral = match.group(2)
        half = bool(match.group(3))
        hour = _CHINESE_DIGITS.get(numeral, int(numeral) if numeral.isdigit() else -1)
        if hour < 0:
            return "", explicit_tz
        if period in {"中午"} and hour < 11 or period in {"下午", "傍晚", "晚上"} and hour < 12:
            hour += 12
        elif period == "凌晨" and hour == 12:
            hour = 0
        minute = 30 if half else 0
        if 0 <= hour <= 23:
            return f"{hour:02d}:{minute:02d}", explicit_tz

    # 24-hour wording: "22点" / "22:30" / "零点"
    match = re.search(r"(?<!\d)(\d{1,2})\s*[:点时]\s*(\d{1,2})?(?!\d)", text)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}", explicit_tz

    # Bare 12-hour wording without a period: "十点" / "8点"
    match = re.search(r"(?<![\d一二两三四五六七八九十])([一二两三四五六七八九十十一十二]|\d{1,2})\s*点(?!\S*[半\d])", text)
    if match:
        numeral = match.group(1)
        hour = _CHINESE_DIGITS.get(numeral, int(numeral) if numeral.isdigit() else -1)
        if hour >= 1:
            hour = hour if hour >= 8 else hour + 12  # "3点" in an evening context
            hour = min(hour, 23)
            return f"{hour:02d}:00", explicit_tz
    return "", explicit_tz


def _parse_schedule(text: str) -> tuple[str, int | None, int | None]:
    """Return (schedule_type, weekday, interval_minutes) from the wording."""
    lowered = text.lower()
    interval = re.search(r"每隔\s*(\d+)\s*(分钟|小时)|每\s*(\d+)\s*(分钟|小时)|every\s+(\d+)\s+(minutes?|hours?)", text)
    if interval or "每隔" in text or "每小时" in lowered:
        minutes = None
        if interval:
            value = int(interval.group(1) or interval.group(3) or interval.group(5))
            unit = interval.group(2) or interval.group(4) or interval.group(6) or ""
            minutes = value * 60 if "小时" in unit or "hour" in unit.lower() else value
        if minutes is None:
            minutes = 60
        return "interval", None, max(1, minutes)

    weekly = re.search(r"每周\s*([一二三四五六日天]|monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)", lowered)
    if weekly:
        token = weekly.group(1)
        for name, value in WEEKDAY_NAMES.items():
            if name == token:
                return "weekly", value, None

    if "每周" in text:
        return "weekly", None, None
    if any(word in text for word in ("每天", "每日", "天天", "daily", "every day", "每一天")):
        return "daily", None, None
    return "once", None, None


def _parse_task_type(text: str) -> tuple[str, str]:
    lowered = text.lower()
    if any(word in lowered for word in ("浏览互动", "自动互动", "养号", "刷时间线", "点赞互动", "engagement")):
        return "x.engagement.run", ""
    if any(word in lowered for word in ("回复", "评论", "reply", "comment")):
        if any(word in lowered for word in ("发布回复", "发布评论", "自动回复", "直接回复", "reply.publish", "publish reply")):
            return "x.reply.publish", ""
        return "x.reply.draft", ""
    if any(word in lowered for word in ("发帖", "发布", "发一条", "发个", "post", "publish")):
        media = "video" if any(word in lowered for word in ("视频", "video", "vlog")) else "image" if any(word in lowered for word in ("图片", "照片", "image", "photo")) else ""
        return "x.post.publish", media
    return "", ""


def _parse_action(text: str) -> str:
    lowered = text.lower()
    if any(word in lowered for word in ("暂停", "停一下", "先别", "pause")):
        return ACTION_PAUSE_TASK
    if any(word in lowered for word in ("恢复", "继续", "resume")):
        return ACTION_RESUME_TASK
    if any(word in lowered for word in ("查询", "看看", "查看", "状态", "inspect", "check")):
        return ACTION_INSPECT
    return ACTION_CREATE_TASK


def _find_role_name(text: str, known_names: list[str]) -> str:
    """Locate a known role name inside the request; longest match wins."""
    best = ""
    for name in known_names:
        needle = str(name or "").strip()
        if needle and needle in text and len(needle) > len(best):
            best = needle
    return best


def parse_action_text(text: str, known_role_names: list[str] | None = None) -> ActionDraft:
    """Rule-based extraction used as the fallback and the validator."""
    lowered = str(text or "").strip()
    if not lowered:
        return ActionDraft()
    local_time, explicit_tz = _parse_chinese_clock(lowered)
    schedule_type, weekday, interval_minutes = _parse_schedule(lowered)
    task_type, media_type = _parse_task_type(lowered)
    region_hint = ""
    for hint, region in REGION_HINTS.items():
        if hint in lowered:
            region_hint = region
            break
    task_reference = ""
    task_ref_match = re.search(
        r"(?:任务|模板|task(?:\s+(?:id|number))?)\s*[:：#]?\s*([A-Za-z0-9\-_.]{4,})",
        lowered,
        re.IGNORECASE,
    )
    if task_ref_match:
        task_reference = task_ref_match.group(1)
    return ActionDraft(
        action=_parse_action(lowered),
        task_type=task_type,
        role_name=_find_role_name(lowered, list(known_role_names or [])),
        schedule_type=schedule_type,
        local_time=local_time,
        weekday=weekday,
        interval_minutes=interval_minutes,
        media_type=media_type,
        explicit_timezone=explicit_tz,
        region_hint=region_hint,
        task_reference=task_reference,
        parser="rules",
    )


async def extract_action_draft(text: str, known_role_names: list[str]) -> ActionDraft:
    """LLM extraction with the rule parser as both prefill and safe fallback."""
    rules_draft = parse_action_text(text, known_role_names)
    client = get_structured_model_client()
    if not client.enabled:
        return rules_draft
    try:
        model_draft = await client.async_action_draft(user_input=text, role_names=known_role_names)
    except ModelClientError:
        return rules_draft
    if model_draft is None:
        return rules_draft
    # The model may only fill free-text slots; unknown values fall back to rules.
    merged = rules_draft.model_copy(
        update={
            "action": model_draft.action if model_draft.action in SUPPORTED_ACTIONS else rules_draft.action,
            "task_type": model_draft.task_type if model_draft.task_type in SUPPORTED_TASK_TYPES else rules_draft.task_type,
            "role_name": str(model_draft.role_name or "").strip() or rules_draft.role_name,
            "schedule_type": model_draft.schedule_type if model_draft.schedule_type in {"once", "daily", "weekly", "interval"} else rules_draft.schedule_type,
            "local_time": _normalize_time(model_draft.local_time) or rules_draft.local_time,
            "weekday": model_draft.weekday if isinstance(model_draft.weekday, int) and 0 <= model_draft.weekday <= 6 else rules_draft.weekday,
            "interval_minutes": model_draft.interval_minutes if isinstance(model_draft.interval_minutes, int) and model_draft.interval_minutes > 0 else rules_draft.interval_minutes,
            "media_type": model_draft.media_type if model_draft.media_type in {"video", "image", "text", ""} else rules_draft.media_type,
            "parser": "llm",
        }
    )
    return merged


async def resolve_role_binding(
    session: AsyncSession, draft: ActionDraft, user: User | None = None
) -> ActionResolution:
    """Resolve role name → ManagedRole → XAccount → BrowserProfile.

    The model never decides the binding: zero matches and multiple matches are
    returned as structured errors for the user to disambiguate.
    """
    name = str(draft.role_name or "").strip()
    role_query = select(ManagedRole).where(ManagedRole.account_id.is_not(None))
    if user is not None:
        allowed_accounts = await accessible_account_ids(session, user)
        role_query = role_query.where(ManagedRole.account_id.in_(allowed_accounts)) if allowed_accounts else role_query.where(False)
    roles = list((await session.scalars(role_query)).all())
    if not name:
        candidates = [
            {"role_id": role.id, "role_name": role.name, "x_account": role.x_account}
            for role in roles[:5]
        ]
        return ActionResolution(error_code=ROLE_NOT_FOUND, message="未识别到角色名称，请指定运营角色。", candidates=candidates)
    exact = [role for role in roles if role.name.strip().casefold() == name.casefold()]
    if not exact:
        exact = [role for role in roles if role.x_account.strip().lstrip("@").casefold() == name.lstrip("@").casefold()]
    if not exact:
        partial = [role for role in roles if name.casefold() in role.name.casefold() or role.name.casefold() in name.casefold()]
        if partial:
            return ActionResolution(
                error_code=ROLE_AMBIGUOUS,
                message=f"角色名称不唯一，请从候选中选择：{'、'.join(role.name for role in partial[:5])}。",
                candidates=[
                    {"role_id": role.id, "role_name": role.name, "x_account": role.x_account}
                    for role in partial[:5]
                ],
            )
        return ActionResolution(error_code=ROLE_NOT_FOUND, message=f"未找到角色「{name}」，请确认角色名称。")
    if len(exact) > 1:
        return ActionResolution(
            error_code=ROLE_AMBIGUOUS,
            message=f"角色名称匹配到多个角色：{'、'.join(role.name for role in exact[:5])}。",
            candidates=[
                {"role_id": role.id, "role_name": role.name, "x_account": role.x_account}
                for role in exact[:5]
            ],
        )
    role = exact[0]
    account = await session.get(XAccount, role.account_id)
    profile = await session.scalar(
        select(BrowserProfile).where(
            BrowserProfile.provider == "bitbrowser", BrowserProfile.account_id == role.account_id
        )
    )
    if account is None:
        return ActionResolution(error_code=ROLE_NOT_FOUND, message="角色绑定的 X 账号不存在。")
    region = normalize_role_region(role.region, (account.metadata_json or {}).get("region"))
    return ActionResolution(
        role_id=role.id,
        role_external_id=role.role_id,
        role_name=role.name,
        account_id=account.id,
        account_username=account.username,
        profile_id=profile.profile_id if profile else "",
        browser_profile_row_id=profile.id if profile else "",
        region=region,
    )


def resolve_timezone(draft: ActionDraft, resolution: ActionResolution) -> str:
    """Explicit user wording > role region; never a fixed UTC offset."""
    if _safe_zone(draft.explicit_timezone):
        return draft.explicit_timezone
    region = normalize_role_region(draft.region_hint, resolution.region)
    if region in REGION_TIMEZONES:
        return REGION_TIMEZONES[region]
    return ""


def compute_next_run_utc(
    schedule_type: str,
    local_time: str,
    timezone_name: str,
    *,
    weekday: int | None = None,
    now: datetime | None = None,
) -> datetime | None:
    """Next UTC occurrence of a local schedule; ZoneInfo keeps DST correct."""
    zone = _safe_zone(timezone_name)
    normalized = _normalize_time(local_time)
    if zone is None or not normalized:
        return None
    reference = now or datetime.now(UTC)
    local_now = reference.astimezone(zone)
    hour, minute = (int(part) for part in normalized.split(":"))
    candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if schedule_type == "weekly" and weekday is not None:
        days_ahead = (weekday - candidate.weekday()) % 7
        if days_ahead == 0 and candidate <= local_now:
            days_ahead = 7
        candidate = candidate + timedelta(days=days_ahead)
    elif candidate <= local_now:
        candidate = candidate + timedelta(days=1)
    return candidate.astimezone(UTC)


def compute_plan_hash(plan: AgentExecutionPlan) -> str:
    """Hash the executable core so confirmation detects any tampering."""
    payload = {
        "action": plan.action,
        "task_type": plan.task_type,
        "role_id": plan.role_id,
        "account_id": plan.account_id,
        "profile_id": plan.profile_id,
        "schedule_type": plan.schedule_type,
        "schedule_config": plan.schedule_config,
        "timezone": plan.timezone,
        "parameters": plan.parameters,
        "dry_run": plan.dry_run,
        "plan_version": plan.plan_version,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_action_plan(
    draft: ActionDraft,
    resolution: ActionResolution,
    timezone_name: str,
    *,
    now: datetime | None = None,
) -> AgentExecutionPlan:
    """Assemble the v2 plan draft. Missing slots are surfaced, never guessed."""
    action = draft.action or ACTION_CREATE_TASK
    if action in {ACTION_PAUSE_TASK, ACTION_RESUME_TASK}:
        missing = [] if draft.task_reference else ["task_reference"]
        parameters: dict[str, Any] = {"source": "agent_action"}
        if draft.task_reference:
            parameters["task_reference"] = draft.task_reference
        plan = AgentExecutionPlan(
            intent=f"action:{action}",
            action=action,
            parameters=parameters,
            steps=[],
            reason="暂停或恢复操作必须由用户确认后执行。",
            dry_run=False,
            approval_required=True,
            planner=draft.parser,
            missing_fields=missing,
            plan_version=PLAN_VERSION,
        )
        plan.steps = _plan_steps(plan, None)
        plan.plan_hash = compute_plan_hash(plan)
        return plan

    missing: list[str] = []
    if not draft.task_type:
        missing.append("task_type")
    if not resolution.role_id:
        missing.append("role")
    if not timezone_name:
        missing.append("timezone")
    if draft.schedule_type != "interval" and not _normalize_time(draft.local_time):
        missing.append("local_time")

    schedule_config: dict[str, Any] = {}
    if _normalize_time(draft.local_time):
        schedule_config["time"] = _normalize_time(draft.local_time)
    if draft.schedule_type == "weekly" and draft.weekday is not None:
        schedule_config["weekday"] = draft.weekday
    if draft.schedule_type == "interval":
        schedule_config["interval_minutes"] = int(draft.interval_minutes or 60)

    parameters: dict[str, Any] = {"source": "agent_action"}
    if draft.media_type:
        parameters["media_type"] = draft.media_type
    if draft.task_reference:
        parameters["task_reference"] = draft.task_reference

    next_run = None
    if draft.schedule_type == "interval":
        next_run = (now or datetime.now(UTC)) + timedelta(minutes=int(draft.interval_minutes or 60))
    else:
        next_run = compute_next_run_utc(
            draft.schedule_type, draft.local_time, timezone_name, weekday=draft.weekday, now=now
        )

    plan = AgentExecutionPlan(
        intent=f"action:{draft.action or ACTION_CREATE_TASK}",
        action=action,
        tools=[draft.task_type] if draft.task_type in SUPPORTED_TASK_TYPES else [],
        task_type=draft.task_type,
        role_id=resolution.role_id,
        role_name=resolution.role_name,
        account_id=resolution.account_id,
        profile_id=resolution.profile_id,
        target_accounts=[resolution.account_id] if resolution.account_id else [],
        schedule_type=draft.schedule_type or "once",
        schedule_config=schedule_config,
        timezone=timezone_name,
        parameters=parameters,
        steps=[],
        reason="",
        dry_run=False,
        approval_required=True,
        planner=draft.parser,
        missing_fields=missing,
        plan_version=PLAN_VERSION,
    )
    plan.steps = _plan_steps(plan, next_run)
    if next_run is not None:
        plan.parameters["next_run_utc"] = next_run.isoformat()
    plan.plan_hash = compute_plan_hash(plan)
    return plan


def _plan_steps(plan: AgentExecutionPlan, next_run: datetime | None) -> list[str]:
    steps = []
    if plan.missing_fields:
        steps.append("补充缺失信息：" + "、".join(plan.missing_fields))
    if plan.action in {ACTION_PAUSE_TASK, ACTION_RESUME_TASK}:
        steps.append(f"校验任务编号：{plan.parameters.get('task_reference') or '待补充'}")
        steps.append("执行权限和任务状态检查")
        steps.append("等待用户确认后" + ("暂停任务" if plan.action == ACTION_PAUSE_TASK else "恢复任务"))
        return steps
    steps.append(f"解析角色与账号绑定：{plan.role_name or '待定'}")
    steps.append("浏览器环境预检（仅打开 Profile，不执行发布）")
    label = {"daily": "每天", "weekly": "每周", "interval": "按间隔", "once": "一次性"}.get(plan.schedule_type, plan.schedule_type)
    when = f"，下次执行 {next_run.astimezone(UTC).isoformat()}" if next_run else ""
    steps.append(f"创建{label}任务{when}，等待审批后由调度器执行")
    return steps


def draft_confirmation_card(plan: AgentExecutionPlan, resolution: ActionResolution) -> dict[str, Any]:
    """The exact card the frontend renders before the user confirms."""
    task_labels = {
        "x.post.publish": "自动发帖",
        "x.reply.draft": "自动回复（草稿）",
        "x.reply.publish": "自动回复（发布）",
        "x.engagement.run": "浏览互动养号",
    }
    schedule_label = {"once": "一次性", "daily": "每天", "weekly": "每周", "interval": "固定间隔"}.get(plan.schedule_type, plan.schedule_type)
    next_run = str(plan.parameters.get("next_run_utc") or "")
    return {
        "任务类型": task_labels.get(plan.task_type, plan.task_type or "未识别"),
        "角色": plan.role_name or "未确定",
        "账号": f"@{resolution.account_username}" if resolution.account_username else "未绑定",
        "Profile": plan.profile_id or "未绑定",
        "地区": resolution.region or "未配置",
        "执行时间": f"{schedule_label} {plan.schedule_config.get('time', '')}".strip(),
        "时区": plan.timezone or "待补充",
        "素材类型": plan.parameters.get("media_type", "自动"),
        "运行模式": "Dry Run 预演" if plan.dry_run else "真实执行",
        "浏览器环境": "已打开，CDP 正常" if plan.environment_check.get("ready") else str(plan.environment_check.get("message") or "未检测"),
        "审批要求": "需要审批" if plan.approval_required else "无需审批",
        "下一次执行": next_run,
        "missing_fields": plan.missing_fields,
    }


class ModelActionDraft(BaseModel):
    """The only shape accepted from the extraction model."""

    action: str = Field(default="", max_length=40)
    task_type: str = Field(default="", max_length=64)
    role_name: str = Field(default="", max_length=160)
    schedule_type: str = Field(default="", max_length=16)
    local_time: str = Field(default="", max_length=5)
    weekday: int | None = None
    interval_minutes: int | None = None
    media_type: str = Field(default="", max_length=16)
    task_reference: str = Field(default="", max_length=160)


def validate_model_action_draft(value: dict[str, Any]) -> ModelActionDraft:
    try:
        return ModelActionDraft.model_validate(value)
    except ValidationError as exc:
        raise ModelClientError("Model action draft does not match the required schema") from exc
