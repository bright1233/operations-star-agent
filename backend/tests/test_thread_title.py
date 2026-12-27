from datetime import datetime
from typing import Self
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.models import AgentThread, Role, User, UserRole
from app.routers.agent import ask_readonly_agent, create_thread, rename_thread
from app.schemas import AgentAskRequest, AgentThreadCreate, AgentThreadUpdate
from app.services import thread_title


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("\u4f60\u597d", "\u65e5\u5e38\u95ee\u5019"),
        ("\u4f60\u6709\u54ea\u4e9b\u529f\u80fd", "\u667a\u80fd\u4f53\u529f\u80fd\u4ecb\u7ecd"),
        ("Tessa Morgan\u6700\u8fd1\u6709\u54ea\u4e9b\u4efb\u52a1", "Tessa Morgan\u4efb\u52a1\u67e5\u8be2"),
        ("\u4e3a\u4ec0\u4e48\u81ea\u52a8\u53d1\u5e16\u5931\u8d25", "\u81ea\u52a8\u53d1\u5e16\u5931\u8d25\u6392\u67e5"),
        ("\u5206\u6790\u6700\u8fd130\u5929\u4e92\u52a8\u8d8b\u52bf", "\u8fd130\u5929\u4e92\u52a8\u8d8b\u52bf\u5206\u6790"),
        ("\u54ea\u4e2a\u7ade\u54c1\u6700\u8fd1\u8868\u73b0\u6700\u597d", "\u7ade\u54c1\u8868\u73b0\u5bf9\u6bd4"),
        ("Tessa Morgan\u6709\u54ea\u4e9b\u89c6\u9891\u7d20\u6750", "Tessa Morgan\u7d20\u6750\u67e5\u8be2"),
    ],
)
def test_local_thread_title_covers_common_operator_questions(message: str, expected: str) -> None:
    assert thread_title.local_thread_title(message) == expected


class _FakeResponse:
    def __init__(self, content: str) -> None:
        self._content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"choices": [{"message": {"content": self._content}}]}


class _FakeClient:
    def __init__(self, response: _FakeResponse) -> None:
        self.response = response

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def post(self, *args, **kwargs) -> _FakeResponse:
        return self.response


@pytest.mark.asyncio
async def test_qwen_title_is_normalized_and_invalid_output_falls_back(monkeypatch) -> None:
    monkeypatch.setattr(thread_title.settings, "llm_api_key", SecretStr("test-key"))
    monkeypatch.setattr(thread_title.settings, "llm_base_url", "https://example.test/v1")
    monkeypatch.setattr(thread_title.settings, "agent_router_model", "qwen3.6-flash")
    monkeypatch.setattr(thread_title.httpx, "AsyncClient", lambda **kwargs: _FakeClient(_FakeResponse('{"title":"自动发帖失败排查。"}')))

    generated = await thread_title.generate_thread_title("为什么自动发帖失败")
    assert generated.title == "自动发帖失败排查"
    assert generated.source == "model"

    monkeypatch.setattr(thread_title.httpx, "AsyncClient", lambda **kwargs: _FakeClient(_FakeResponse("not json")))
    fallback = await thread_title.generate_thread_title("为什么自动发帖失败")
    assert fallback.title == "自动发帖失败排查"
    assert fallback.source == "local"


async def _new_admin() -> User:
    user = User(email=f"thread-title-{uuid4()}@example.com", password_hash="test", display_name="Title tester")
    async with SessionLocal() as session:
        session.add(user)
        await session.flush()
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        session.add(UserRole(user_id=user.id, role_id=role.id))
        await session.commit()
    return user


@pytest.mark.asyncio
async def test_manual_rename_locks_automatic_title() -> None:
    await init_db()
    user = await _new_admin()
    async with SessionLocal() as session:
        thread = await create_thread(AgentThreadCreate(), session, user)
        renamed = await rename_thread(thread.id, AgentThreadUpdate(title="固定标题"), session, user)
        assert renamed.title == "固定标题"
        assert renamed.title_source == "manual"
        assert renamed.title_locked is True
        assert renamed.title_generated_at is None
        await session.delete(renamed)
        await session.delete(user)
        await session.commit()


@pytest.mark.asyncio
async def test_first_question_generates_title_only_once(monkeypatch) -> None:
    await init_db()
    user = await _new_admin()
    calls = 0

    async def fake_generate(message: str) -> thread_title.ThreadTitle:
        nonlocal calls
        calls += 1
        return thread_title.ThreadTitle("任务状态查询", "local")

    monkeypatch.setattr("app.routers.agent.generate_thread_title", fake_generate)
    async with SessionLocal() as session:
        thread = await create_thread(AgentThreadCreate(), session, user)
        first = await ask_readonly_agent(AgentAskRequest(thread_id=thread.id, message="最近有哪些任务"), session, user)
        second = await ask_readonly_agent(AgentAskRequest(thread_id=thread.id, message="失败任务有哪些"), session, user)
        refreshed = await session.get(AgentThread, thread.id)
        assert first.thread_title == "任务状态查询"
        assert second.thread_title == "任务状态查询"
        assert refreshed is not None
        assert refreshed.title_source == "local"
        assert refreshed.title_generated_at is not None
        assert isinstance(refreshed.title_generated_at, datetime)
        assert calls == 1
        await session.delete(refreshed)
        await session.delete(user)
        await session.commit()
