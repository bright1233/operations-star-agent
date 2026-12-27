"""Scoped conversation and durable memory services for the Agent system.

Graph state and structured handoffs are intentionally kept separate from this
module. This module stores facts that may survive a run and applies the
user/account boundary before returning them to a graph.
"""

import hashlib
import re
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.metrics import MEMORY_EXPIRED, MEMORY_RETRIEVALS, MEMORY_WRITES
from app.models import AgentMemory, AgentMessage, AgentThread

RECENT_MESSAGE_LIMIT = 8
RECENT_MESSAGE_MAX_CHARS = 800
MEMORY_CONTENT_MAX_CHARS = 8000
MEMORY_STATUSES = frozenset({"candidate", "confirmed", "rejected", "superseded", "expired"})
CONFIRMED_MEMORY_STATUS = "confirmed"


@dataclass(frozen=True)
class MemoryCandidate:
    """A proposed durable memory that still needs explicit review."""

    memory_type: str
    slot_key: str
    content: str
    normalized_key: str
    account_id: str | None
    managed_role_id: str | None
    confidence: float
    importance: float
    source_ref: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "memory_type": self.memory_type,
            "slot_key": self.slot_key,
            "content": self.content,
            "normalized_key": self.normalized_key,
            "account_id": self.account_id,
            "managed_role_id": self.managed_role_id,
            "confidence": self.confidence,
            "importance": self.importance,
            "source_ref": self.source_ref,
            "status": "candidate",
        }


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}", str(value).lower())
        if token not in {"这个", "那个", "以后", "默认", "请记住"}
    }


def normalize_memory_key(memory_type: str, content: str, *, slot_key: str | None = None) -> str:
    """Create a stable key; semantic slots supersede conflicting values."""
    normalized = re.sub(r"\s+", " ", str(slot_key or content).strip().casefold())
    digest = hashlib.sha256(f"{memory_type.strip().lower()}:{normalized}".encode()).hexdigest()
    return digest[:40]


def _scope_clause(account_ids: list[str], managed_role_id: str | None = None):
    if account_ids:
        clause = or_(AgentMemory.account_id.is_(None), AgentMemory.account_id.in_(account_ids))
    else:
        # An empty scope means user-level memory only. It must never mean all
        # accounts belonging to the user.
        clause = AgentMemory.account_id.is_(None)
    if managed_role_id:
        clause = and_(clause, or_(AgentMemory.managed_role_id.is_(None), AgentMemory.managed_role_id == managed_role_id))
    else:
        clause = and_(clause, AgentMemory.managed_role_id.is_(None))
    return clause


async def load_recent_messages(
    session: AsyncSession, thread_id: str, limit: int = RECENT_MESSAGE_LIMIT
) -> list[dict[str, str]]:
    messages = list(
        (
            await session.scalars(
                select(AgentMessage)
                .where(AgentMessage.thread_id == thread_id)
                .order_by(AgentMessage.created_at.desc())
                .limit(max(1, min(limit, RECENT_MESSAGE_LIMIT)))
            )
        ).all()
    )
    return [
        {"role": message.role, "content": message.content[:RECENT_MESSAGE_MAX_CHARS]}
        for message in reversed(messages)
    ]


def update_thread_context(
    thread: AgentThread, result: dict[str, Any], intent: str
) -> dict[str, Any]:
    context = deepcopy(thread.context_json or {})
    role_filter = result.get("role_filter") or {}
    if role_filter.get("matched"):
        context["role"] = {
            "name": str(role_filter.get("name") or ""),
            "role_id": str(role_filter.get("role_id") or ""),
            "managed_role_id": str(role_filter.get("managed_role_id") or ""),
        }
    elif role_filter.get("requested") == "":
        context.pop("role", None)
    task_filter = result.get("task_filter") or {}
    if task_filter.get("type") or task_filter.get("label"):
        context["task_type"] = {
            "type": str(task_filter.get("type") or ""),
            "label": str(task_filter.get("label") or ""),
        }
    date_start = str(task_filter.get("start_date") or "")
    date_end = str(task_filter.get("end_date") or "")
    if date_start and date_end:
        context["date_range"] = {"start": date_start, "end": date_end}
    context["last_intent"] = intent
    context["updated_at"] = datetime.now(UTC).isoformat()
    thread.context_json = context
    return context


def build_thread_summary(
    thread: AgentThread, result: dict[str, Any], intent: str
) -> str:
    """Build a compact conversation summary instead of storing only the last answer."""
    context = thread.context_json or {}
    role = (context.get("role") or {}).get("name") or ""
    date_range = context.get("date_range") or {}
    scope = f"角色={role}" if role else "未指定角色"
    if date_range.get("start") and date_range.get("end"):
        scope += f"，时间={date_range['start']}至{date_range['end']}"
    answer = re.sub(r"\s+", " ", str(result.get("answer") or "")).strip()
    return f"最近意图={intent}；{scope}；最近结论={answer}"[:2000]


def _memory_score(memory: AgentMemory, query: str) -> float:
    if not query.strip():
        return float(memory.importance or 0.5) + float(memory.confidence or 0.5)
    query_tokens = _tokens(query)
    content_tokens = _tokens(memory.content)
    overlap = len(query_tokens & content_tokens)
    type_bonus = 0.2 if any(token in str(memory.memory_type).lower() for token in query_tokens) else 0.0
    if overlap == 0 and type_bonus == 0:
        return 0.0
    return overlap * 2.0 + type_bonus + float(memory.importance or 0.5) + float(memory.confidence or 0.5)


def _memory_payload(memory: AgentMemory) -> dict[str, Any]:
    return {
        "id": memory.id,
        "memory_type": memory.memory_type,
        "slot_key": memory.slot_key,
        "account_id": memory.account_id,
        "managed_role_id": memory.managed_role_id,
        "content": memory.content,
        "source_ref": memory.source_ref,
        "metadata": memory.metadata_json or {},
        "status": memory.status,
        "confidence": float(memory.confidence or 0.0),
        "importance": float(memory.importance or 0.0),
        "expires_at": memory.expires_at,
        "last_used_at": memory.last_used_at,
    }


def memory_to_dict(memory: AgentMemory) -> dict[str, Any]:
    """Serialize a memory for API responses and SSE payloads."""
    return _memory_payload(memory)


async def load_account_memories(
    session: AsyncSession,
    user_id: str,
    account_ids: list[str] | tuple[str, ...] | None = None,
    *,
    managed_role_id: str | None = None,
    query: str = "",
    limit: int | None = None,
    include_candidates: bool = False,
) -> list[dict[str, Any]]:
    """Load scoped memories with status, expiry and lightweight relevance ranking."""
    now = datetime.now(UTC)
    normalized = sorted({str(item).strip() for item in (account_ids or []) if str(item).strip()})
    statuses = {CONFIRMED_MEMORY_STATUS}
    if include_candidates:
        statuses.add("candidate")
    retrieval_limit = max(1, int(limit if limit is not None else settings.agent_memory_retrieval_limit))
    rows = list(
        (
            await session.scalars(
                select(AgentMemory)
                .where(
                    AgentMemory.user_id == user_id,
                    AgentMemory.active.is_(True),
                    AgentMemory.status.in_(statuses),
                    AgentMemory.expires_at.is_(None) | (AgentMemory.expires_at > now),
                    _scope_clause(normalized, managed_role_id),
                )
                .order_by(AgentMemory.importance.desc(), AgentMemory.updated_at.desc())
                .limit(max(retrieval_limit * 4, 24))
            )
        ).all()
    )
    scored = [(item, _memory_score(item, query)) for item in rows]
    if query.strip():
        scored = [item for item in scored if item[1] >= settings.agent_memory_min_relevance_score]
    ranked = [item for item, _score in sorted(scored, key=lambda pair: pair[1], reverse=True)[:retrieval_limit]]
    MEMORY_RETRIEVALS.labels(status="hit" if ranked else "miss").inc()
    for memory in ranked:
        memory.last_used_at = now
    return [_memory_payload(memory) for memory in ranked]


async def remember_account_preference(
    session: AsyncSession,
    *,
    user_id: str,
    content: str,
    memory_type: str = "operator_preference",
    slot_key: str | None = None,
    account_id: str | None = None,
    managed_role_id: str | None = None,
    source_ref: str = "",
    metadata: dict[str, Any] | None = None,
    ttl_days: int | None = None,
    status: str = CONFIRMED_MEMORY_STATUS,
    confidence: float = 1.0,
    importance: float = 0.5,
    normalized_key: str | None = None,
    supersedes_id: str | None = None,
) -> AgentMemory:
    """Create a memory or reviewed candidate and preserve superseded history."""
    if status not in MEMORY_STATUSES:
        raise ValueError(f"Unsupported memory status: {status}")
    clean_content = str(content).strip()[:MEMORY_CONTENT_MAX_CHARS]
    if not clean_content:
        raise ValueError("Memory content cannot be empty")
    semantic_slot = str(slot_key or "").strip()[:80]
    key = normalized_key or normalize_memory_key(memory_type, clean_content, slot_key=semantic_slot or None)
    memory = AgentMemory(
        user_id=user_id,
        account_id=account_id,
        managed_role_id=managed_role_id,
        memory_type=memory_type[:40],
        slot_key=semantic_slot,
        normalized_key=key[:160],
        content=clean_content,
        source_ref=str(source_ref).strip()[:200],
        metadata_json=dict(metadata or {}),
        importance=max(0.0, min(1.0, float(importance))),
        status=status,
        confidence=max(0.0, min(1.0, float(confidence))),
        expires_at=datetime.now(UTC)
        + timedelta(days=ttl_days if ttl_days is not None else settings.agent_memory_default_ttl_days)
        if (ttl_days if ttl_days is not None else settings.agent_memory_default_ttl_days)
        else None,
        supersedes_id=supersedes_id,
    )
    if status == CONFIRMED_MEMORY_STATUS:
        existing_query = select(AgentMemory).where(
            AgentMemory.user_id == user_id,
            AgentMemory.memory_type == memory_type[:40],
            AgentMemory.slot_key == semantic_slot,
            AgentMemory.normalized_key == key[:160],
            AgentMemory.active.is_(True),
            AgentMemory.status == CONFIRMED_MEMORY_STATUS,
        )
        if account_id is None:
            existing_query = existing_query.where(AgentMemory.account_id.is_(None))
        else:
            existing_query = existing_query.where(AgentMemory.account_id == account_id)
        if managed_role_id is None:
            existing_query = existing_query.where(AgentMemory.managed_role_id.is_(None))
        else:
            existing_query = existing_query.where(AgentMemory.managed_role_id == managed_role_id)
        previous = list((await session.scalars(existing_query)).all())
        for item in previous:
            item.active = False
            item.status = "superseded"
            memory.supersedes_id = memory.supersedes_id or item.id
    session.add(memory)
    await session.flush()
    MEMORY_WRITES.labels(status=status).inc()
    return memory


async def create_memory_candidates(
    session: AsyncSession,
    *,
    user_id: str,
    candidates: Iterable[MemoryCandidate],
) -> list[AgentMemory]:
    created: list[AgentMemory] = []
    for candidate in candidates:
        duplicate = await session.scalar(
            select(AgentMemory).where(
                AgentMemory.user_id == user_id,
                AgentMemory.normalized_key == candidate.normalized_key,
                AgentMemory.account_id == candidate.account_id,
                AgentMemory.managed_role_id == candidate.managed_role_id,
                AgentMemory.status.in_(("candidate", "confirmed")),
                AgentMemory.active.is_(True),
            )
        )
        if duplicate is not None:
            continue
        created.append(
            await remember_account_preference(
                session,
                user_id=user_id,
                content=candidate.content,
                memory_type=candidate.memory_type,
                slot_key=candidate.slot_key,
                account_id=candidate.account_id,
                managed_role_id=candidate.managed_role_id,
                source_ref=candidate.source_ref,
                ttl_days=settings.agent_memory_candidate_ttl_days,
                status="candidate",
                confidence=candidate.confidence,
                importance=candidate.importance,
                normalized_key=candidate.normalized_key,
            )
        )
    return created


async def review_memory(
    session: AsyncSession,
    *,
    memory_id: str,
    user_id: str,
    approve: bool,
    reviewer_id: str | None = None,
) -> AgentMemory | None:
    memory = await session.scalar(
        select(AgentMemory).where(AgentMemory.id == memory_id, AgentMemory.user_id == user_id)
    )
    if memory is None:
        return None
    if approve:
        previous_query = select(AgentMemory).where(
            AgentMemory.user_id == user_id,
            AgentMemory.memory_type == memory.memory_type,
            AgentMemory.slot_key == memory.slot_key,
            AgentMemory.normalized_key == memory.normalized_key,
            AgentMemory.active.is_(True),
            AgentMemory.status == CONFIRMED_MEMORY_STATUS,
            AgentMemory.id != memory.id,
        )
        if memory.account_id is None:
            previous_query = previous_query.where(AgentMemory.account_id.is_(None))
        else:
            previous_query = previous_query.where(AgentMemory.account_id == memory.account_id)
        if memory.managed_role_id is None:
            previous_query = previous_query.where(AgentMemory.managed_role_id.is_(None))
        else:
            previous_query = previous_query.where(AgentMemory.managed_role_id == memory.managed_role_id)
        for previous in (await session.scalars(previous_query)).all():
            previous.active = False
            previous.status = "superseded"
            memory.supersedes_id = memory.supersedes_id or previous.id
        memory.status = CONFIRMED_MEMORY_STATUS
        memory.active = True
        MEMORY_WRITES.labels(status="confirmed").inc()
    else:
        memory.status = "rejected"
        memory.active = False
        MEMORY_WRITES.labels(status="rejected").inc()
    metadata = dict(memory.metadata_json or {})
    metadata.update({"reviewed_by": reviewer_id or user_id, "reviewed_at": datetime.now(UTC).isoformat()})
    memory.metadata_json = metadata
    await session.flush()
    return memory


async def cleanup_expired_memories(
    session: AsyncSession, *, now: datetime | None = None, limit: int = 1000
) -> int:
    current = now or datetime.now(UTC)
    rows = list(
        (
            await session.scalars(
                select(AgentMemory)
                .where(
                    AgentMemory.active.is_(True),
                    AgentMemory.expires_at.is_not(None),
                    AgentMemory.expires_at <= current,
                )
                .limit(max(1, limit))
            )
        ).all()
    )
    for memory in rows:
        memory.active = False
        memory.status = "expired"
    if rows:
        MEMORY_EXPIRED.inc(len(rows))
    return len(rows)


def extract_memory_candidates(
    message: str,
    *,
    account_ids: list[str] | tuple[str, ...] | None = None,
    managed_role_id: str | None = None,
    source_ref: str = "",
) -> list[MemoryCandidate]:
    """Extract only explicit preference statements; task requests are excluded."""
    text = re.sub(r"\s+", " ", str(message).strip())
    if not text or not re.search(r"记住|以后|默认|偏好|习惯|长期|remember|default|prefer", text, re.IGNORECASE):
        return []
    if re.search(r"每天|定时|发帖|发布|回复|执行任务|暂停任务|恢复任务|schedule|publish|execute", text, re.IGNORECASE) and not re.search(
        r"默认|偏好|习惯|记住|prefer|default", text, re.IGNORECASE
    ):
        return []
    normalized_accounts = [str(item).strip() for item in (account_ids or []) if str(item).strip()]
    account_id = normalized_accounts[0] if len(normalized_accounts) == 1 else None
    candidates: list[MemoryCandidate] = []

    language = re.search(
        r"(?:(?:默认|以后|长期)\s*){0,2}(?:使用|发布|回复使用|输出)?\s*(中文|英文|英语|English|Chinese)",
        text,
        re.IGNORECASE,
    )
    if language:
        language_name = language.group(1)
        content = f"默认使用{language_name}进行运营内容生成和回复"
        candidates.append(
            MemoryCandidate(
                memory_type="account_preference" if account_id else "operator_preference",
                slot_key="language",
                content=content,
                normalized_key=normalize_memory_key("language", content, slot_key="language"),
                account_id=account_id,
                managed_role_id=managed_role_id,
                confidence=0.92,
                importance=0.75,
                source_ref=source_ref,
            )
        )

    region = re.search(r"(?:面向|目标地区|地区偏好|面向地区)\s*([\u4e00-\u9fffA-Za-z ]{2,40})", text, re.IGNORECASE)
    if region:
        content = f"目标运营地区为{region.group(1).strip()}"
        candidates.append(
            MemoryCandidate(
                memory_type="account_strategy" if account_id else "operator_preference",
                slot_key="region",
                content=content,
                normalized_key=normalize_memory_key("region", content, slot_key="region"),
                account_id=account_id,
                managed_role_id=managed_role_id,
                confidence=0.84,
                importance=0.7,
                source_ref=source_ref,
            )
        )
    return candidates
