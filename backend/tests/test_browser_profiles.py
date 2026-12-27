from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.core.security import hash_password
from app.db import SessionLocal, init_db
from app.models import AuditLog, BrowserProfile, BrowserProfileEvent, Role, User, UserRole, XAccount
from app.routers.accounts import import_existing_accounts
from app.routers.browser_profiles import (
    bind_browser_profile,
    check_browser_profile_health,
    create_browser_profile,
    list_browser_profile_events,
    list_browser_profiles,
)
from app.routers.system import tool_preflight
from app.schemas import BrowserProfileBindRequest, BrowserProfileCreate
from app.worker.tasks import _browser_profile_gate


async def _admin(session, email: str) -> User:
    role = await session.scalar(select(Role).where(Role.name == "admin"))
    assert role is not None
    user = User(email=email, password_hash=hash_password("browser-password"), display_name="Browser admin")
    session.add(user)
    await session.flush()
    session.add(UserRole(user_id=user.id, role_id=role.id))
    await session.commit()
    return user


async def _cleanup(session, user: User, *, account_ids: list[str] | None = None, profile_ids: list[str] | None = None) -> None:
    profile_ids = profile_ids or []
    account_ids = account_ids or []
    if profile_ids:
        await session.execute(delete(BrowserProfileEvent).where(BrowserProfileEvent.profile_id.in_(profile_ids)))
        await session.execute(delete(BrowserProfile).where(BrowserProfile.id.in_(profile_ids)))
    await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
    await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
    await session.execute(delete(User).where(User.id == user.id))
    if account_ids:
        await session.execute(delete(XAccount).where(XAccount.id.in_(account_ids)))
    await session.commit()


@pytest.mark.asyncio
async def test_browser_profile_lifecycle_and_health_event() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await _admin(session, f"browser-profile-{uuid4()}@example.com")
        account = XAccount(username=f"browser_{uuid4().hex[:8]}", display_name="Browser account")
        session.add(account)
        await session.commit()

        profile = await create_browser_profile(
            BrowserProfileCreate(provider="bitbrowser", name="Local browser", profile_id=f"profile-{uuid4()}"),
            session,
            user,
        )
        assert profile.api_base_url == "http://127.0.0.1:54345"
        assert profile.status == "active"
        visible = await list_browser_profiles(session, user)
        assert profile.id in {item.id for item in visible}

        bound = await bind_browser_profile(profile.id, BrowserProfileBindRequest(account_id=account.id), session, user)
        assert bound.account_id == account.id
        health = await check_browser_profile_health(profile.id, session, user)
        assert health.reachable in {True, False}
        assert health.status in {"active", "unhealthy", "auth_expired"}
        events = await list_browser_profile_events(profile.id, session, user)
        assert events and events[0]["event_type"] == "health_check"

        profile.status = "paused"
        await session.commit()
        gate = await _browser_profile_gate(
            "x.reply.publish", {}, {"account_ids": [account.id], "allow_external_execution": True}
        )
        assert gate is not None and gate["error_code"] == "BROWSER_PROFILE_UNHEALTHY"
        await _cleanup(session, user, account_ids=[account.id], profile_ids=[profile.id])


@pytest.mark.asyncio
async def test_browser_profile_rejects_credential_bearing_endpoint() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await _admin(session, f"browser-invalid-{uuid4()}@example.com")
        with pytest.raises(HTTPException) as error:
            await create_browser_profile(
                BrowserProfileCreate(
                    provider="edge_cdp",
                    profile_id=f"profile-{uuid4()}",
                    cdp_endpoint="http://user:password@127.0.0.1:9222",
                ),
                session,
                user,
            )
        assert error.value.status_code == 422
        await _cleanup(session, user)


@pytest.mark.asyncio
async def test_existing_account_import_creates_controlled_profile(tmp_path: Path, monkeypatch) -> None:
    await init_db()
    accounts_path = tmp_path / "accounts.json"
    roles_path = tmp_path / "roles.json"
    accounts_path.write_text(
        '{"bitBrowserApiUrl":"http://127.0.0.1:54345","accounts":[{"accountId":"source-1","profileId":"profile-1","windowName":"Brand window","enabled":true,"dailyLimit":5}]}',
        encoding="utf-8",
    )
    roles_path.write_text(
        '{"roles":[{"bitBrowserProfileId":"profile-1","roleId":"role-1","roleName":"Brand","xAccount":"brand_one"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr("app.routers.accounts.settings.existing_accounts_path", str(accounts_path))
    monkeypatch.setattr("app.routers.accounts.settings.existing_roles_path", str(roles_path))
    async with SessionLocal() as session:
        user = await _admin(session, f"browser-import-{uuid4()}@example.com")
        result = await import_existing_accounts(session, user)
        assert result.imported == 1
        profile = await session.scalar(select(BrowserProfile).where(BrowserProfile.profile_id == "profile-1"))
        assert profile is not None and profile.account_id == result.accounts[0].id
        await _cleanup(session, user, account_ids=[result.accounts[0].id], profile_ids=[profile.id])


@pytest.mark.asyncio
async def test_existing_import_does_not_overwrite_web_account_status(tmp_path: Path, monkeypatch) -> None:
    await init_db()
    accounts_path = tmp_path / "accounts.json"
    roles_path = tmp_path / "roles.json"
    accounts_path.write_text(
        '{"accounts":[{"accountId":"source-1","profileId":"profile-1","windowName":"Brand window","enabled":false}]}',
        encoding="utf-8",
    )
    roles_path.write_text(
        '{"roles":[{"bitBrowserProfileId":"profile-1","roleId":"role-1","roleName":"Brand","xAccount":"brand_one"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr("app.routers.accounts.settings.existing_accounts_path", str(accounts_path))
    monkeypatch.setattr("app.routers.accounts.settings.existing_roles_path", str(roles_path))
    async with SessionLocal() as session:
        user = await _admin(session, f"browser-import-status-{uuid4()}@example.com")
        account = XAccount(username="brand_one", display_name="Brand", status="paused")
        session.add(account)
        await session.commit()
        result = await import_existing_accounts(session, user)
        imported = result.accounts[0]
        profile = await session.scalar(select(BrowserProfile).where(BrowserProfile.profile_id == "profile-1"))
        assert imported.status == "paused"
        assert profile is not None and profile.status == "active"
        await _cleanup(session, user, account_ids=[account.id], profile_ids=[profile.id])


@pytest.mark.asyncio
async def test_tool_preflight_requires_active_controlled_profile() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await _admin(session, f"browser-preflight-{uuid4()}@example.com")
        account = XAccount(username=f"preflight_{uuid4().hex[:8]}", display_name="Preflight account")
        session.add(account)
        await session.commit()
        profile = await create_browser_profile(
            BrowserProfileCreate(profile_id=f"preflight-profile-{uuid4()}"), session, user
        )
        await bind_browser_profile(profile.id, BrowserProfileBindRequest(account_id=account.id), session, user)
        result = await tool_preflight(account.id, session, user)
        check = next(item for item in result["checks"] if item["name"] == "controlled_browser_profile")
        assert check["ok"] is True
        profile.status = "paused"
        await session.commit()
        result = await tool_preflight(account.id, session, user)
        check = next(item for item in result["checks"] if item["name"] == "controlled_browser_profile")
        assert check["ok"] is False
        await _cleanup(session, user, account_ids=[account.id], profile_ids=[profile.id])
