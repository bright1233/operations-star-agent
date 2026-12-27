from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.db import SessionLocal, init_db
from app.models import (
    AuditLog,
    BrowserProfile,
    BrowserProfileEvent,
    ManagedRole,
    Role,
    User,
    UserAccountScope,
    UserRole,
    XAccount,
)
from app.services import browser_prepare
from app.services.browser_prepare import (
    ACCOUNT_SCOPE_DENIED,
    BITBROWSER_UNREACHABLE,
    CDP_NOT_READY,
    PROFILE_NOT_BOUND,
    PROFILE_NOT_FOUND,
    ROLE_NOT_FOUND,
    prepare_role_environment,
)


async def _seed_role_with_profile(session, *, email_domain="prepare"):
    """Create user + role + account + bound browser profile."""
    from sqlalchemy import select

    from app.models import UserRole

    user = User(email=f"{email_domain}-{uuid4()}@example.com", password_hash="test", display_name="Prepare Op")
    session.add(user)
    await session.flush()
    admin = await session.scalar(select(Role).where(Role.name == "admin"))
    session.add(UserRole(user_id=user.id, role_id=admin.id))
    account = XAccount(username=f"prep_{uuid4().hex[:10]}", display_name="Prep", status="active")
    session.add(account)
    await session.flush()
    session.add(UserAccountScope(user_id=user.id, account_id=account.id))
    role = ManagedRole(
        role_id=f"ext-{uuid4().hex[:8]}",
        name=f"Prep Role {uuid4().hex[:4]}",
        profile_id=f"p-{uuid4().hex[:8]}",
        account_id=account.id,
        x_account=account.username,
        region="US",
    )
    session.add(role)
    profile = BrowserProfile(provider="bitbrowser", profile_id=role.profile_id, account_id=account.id, status="active")
    session.add(profile)
    await session.flush()
    return user, role, account, profile


async def _purge(session, user, role, account, profile) -> None:
    """Remove seeded rows; later suites resolve roles against the whole table."""
    if profile is not None:
        await session.execute(
            delete(BrowserProfileEvent).where(BrowserProfileEvent.profile_id == profile.id)
        )
        await session.execute(delete(BrowserProfile).where(BrowserProfile.id == profile.id))
    await session.execute(delete(AuditLog).where(AuditLog.actor_id == user.id))
    if role is not None:
        await session.execute(delete(ManagedRole).where(ManagedRole.id == role.id))
    if account is not None:
        await session.execute(delete(UserAccountScope).where(UserAccountScope.account_id == account.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
    await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
    await session.execute(delete(User).where(User.id == user.id))
    await session.commit()


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch):
    monkeypatch.setattr(browser_prepare.settings, "browser_prepare_open_wait_seconds", 0.0)
    monkeypatch.setattr(browser_prepare.settings, "browser_prepare_retry_base_seconds", 0.0)


@pytest.mark.asyncio
async def test_prepare_returns_role_not_found() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = User(email=f"pnf-{uuid4()}@example.com", password_hash="test")
        session.add(user)
        await session.flush()
        result = await prepare_role_environment(session, role_id=str(uuid4()), user=user)
        assert result.ready is False
        assert result.error_code == ROLE_NOT_FOUND
        await _purge(session, user, None, None, None)


@pytest.mark.asyncio
async def test_prepare_requires_bound_profile() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = User(email=f"nobind-{uuid4()}@example.com", password_hash="test")
        account = XAccount(username=f"nb_{uuid4().hex[:10]}", status="active")
        session.add_all([user, account])
        await session.flush()
        role = ManagedRole(
            role_id=f"ext-{uuid4().hex[:8]}", name="No Bind", profile_id=f"p-{uuid4().hex[:8]}", account_id=None
        )
        session.add(role)
        await session.flush()
        result = await prepare_role_environment(session, role_id=role.id, user=user)
        assert result.error_code == PROFILE_NOT_BOUND
        await _purge(session, user, role, account, None)


@pytest.mark.asyncio
async def test_prepare_denies_out_of_scope_user() -> None:
    await init_db()
    async with SessionLocal() as session:
        owner, role, account, profile = await _seed_role_with_profile(session, email_domain="scope-owner")
        outsider = User(email=f"outsider-{uuid4()}@example.com", password_hash="test")
        session.add(outsider)
        await session.flush()
        result = await prepare_role_environment(session, role_id=role.id, user=outsider)
        assert result.error_code == ACCOUNT_SCOPE_DENIED
        # The in-scope owner resolves further (BitBrowser check runs next).
        async def _unreachable():
            return False

        monkey = pytest.MonkeyPatch()
        monkey.setattr(browser_prepare, "check_api_available", _unreachable)
        try:
            result = await prepare_role_environment(session, role_id=role.id, user=owner)
            assert result.error_code == BITBROWSER_UNREACHABLE
        finally:
            monkey.undo()
        await _purge(session, owner, role, account, profile)


@pytest.mark.asyncio
async def test_prepare_reports_missing_remote_profile(monkeypatch) -> None:
    await init_db()
    async with SessionLocal() as session:
        user, role, account, profile = await _seed_role_with_profile(session)
        async def _api_ok():
            return True

        monkeypatch.setattr(browser_prepare, "check_api_available", _api_ok)
        async def _no_profile(_pid):
            return None

        monkeypatch.setattr(browser_prepare, "find_remote_profile", _no_profile)
        result = await prepare_role_environment(session, role_id=role.id, user=user)
        assert result.error_code == PROFILE_NOT_FOUND
        await _purge(session, user, role, account, profile)


@pytest.mark.asyncio
async def test_prepare_reuses_live_cdp_endpoint(monkeypatch) -> None:
    await init_db()
    async with SessionLocal() as session:
        user, role, account, profile = await _seed_role_with_profile(session)
        profile.cdp_endpoint = "http://127.0.0.1:9000"
        await session.flush()
        opened = []
        async def _api_ok():
            return True

        monkeypatch.setattr(browser_prepare, "check_api_available", _api_ok)
        async def _profile_exists(_pid):
            return {"id": _pid}

        monkeypatch.setattr(browser_prepare, "find_remote_profile", _profile_exists)
        async def _ready(endpoint):
            return {"ready": True, "webSocketDebuggerUrl": f"ws://{endpoint}/devtools/1"}

        monkeypatch.setattr(browser_prepare, "check_cdp_ready", _ready)

        async def _open(_pid):
            opened.append(_pid)
            return "http://127.0.0.1:9001"

        monkeypatch.setattr(browser_prepare, "open_profile", _open)
        result = await prepare_role_environment(session, role_id=role.id, user=user)
        assert result.ready is True
        assert result.cdp_ready is True
        assert result.attempts == 1
        assert opened == []  # already-open profile is reused, not re-opened
        await _purge(session, user, role, account, profile)


@pytest.mark.asyncio
async def test_prepare_retries_then_succeeds(monkeypatch) -> None:
    await init_db()
    async with SessionLocal() as session:
        user, role, account, profile = await _seed_role_with_profile(session)
        async def _api_ok():
            return True

        monkeypatch.setattr(browser_prepare, "check_api_available", _api_ok)
        async def _profile_exists(_pid):
            return {"id": _pid}

        monkeypatch.setattr(browser_prepare, "find_remote_profile", _profile_exists)
        calls = {"n": 0}

        async def _flaky_open(_pid):
            calls["n"] += 1
            if calls["n"] == 1:
                raise browser_prepare.BitBrowserError("busy")
            return "http://127.0.0.1:9002"

        monkeypatch.setattr(browser_prepare, "open_profile", _flaky_open)
        probes = {"n": 0}

        async def _probe(endpoint):
            probes["n"] += 1
            if endpoint == "http://127.0.0.1:9002":
                return {"ready": True, "webSocketDebuggerUrl": "ws://ok"}
            return {"ready": False, "error_code": CDP_NOT_READY}

        monkeypatch.setattr(browser_prepare, "check_cdp_ready", _probe)
        result = await prepare_role_environment(session, role_id=role.id, user=user)
        assert result.ready is True
        assert result.attempts == 2
        assert result.opened is True
        await _purge(session, user, role, account, profile)


@pytest.mark.asyncio
async def test_prepare_fails_after_all_attempts(monkeypatch) -> None:
    await init_db()
    async with SessionLocal() as session:
        user, role, account, profile = await _seed_role_with_profile(session)
        async def _api_ok():
            return True

        monkeypatch.setattr(browser_prepare, "check_api_available", _api_ok)
        async def _profile_exists(_pid):
            return {"id": _pid}

        monkeypatch.setattr(browser_prepare, "find_remote_profile", _profile_exists)

        async def _open(_pid):
            return "http://127.0.0.1:9003"

        async def _never_ready(_endpoint):
            return {"ready": False, "error_code": CDP_NOT_READY}

        monkeypatch.setattr(browser_prepare, "open_profile", _open)
        monkeypatch.setattr(browser_prepare, "check_cdp_ready", _never_ready)
        result = await prepare_role_environment(session, role_id=role.id, user=user)
        assert result.ready is False
        assert result.error_code == CDP_NOT_READY
        assert result.attempts == 3
        await _purge(session, user, role, account, profile)


@pytest.mark.asyncio
async def test_prepare_records_profile_events(monkeypatch) -> None:
    from sqlalchemy import select

    from app.models import BrowserProfileEvent

    await init_db()
    async with SessionLocal() as session:
        user, role, account, profile = await _seed_role_with_profile(session)
        async def _api_ok():
            return True

        monkeypatch.setattr(browser_prepare, "check_api_available", _api_ok)
        async def _profile_exists(_pid):
            return {"id": _pid}

        monkeypatch.setattr(browser_prepare, "find_remote_profile", _profile_exists)

        async def _open(_pid):
            return "http://127.0.0.1:9004"

        async def _ready(_endpoint):
            return {"ready": True, "webSocketDebuggerUrl": "ws://ok"}

        monkeypatch.setattr(browser_prepare, "open_profile", _open)
        monkeypatch.setattr(browser_prepare, "check_cdp_ready", _ready)
        result = await prepare_role_environment(session, role_id=role.id, user=user)
        await session.commit()
        assert result.ready is True
        events = list(
            (
                await session.scalars(
                    select(BrowserProfileEvent).where(BrowserProfileEvent.profile_id == profile.id)
                )
            ).all()
        )
        assert events and events[-1].event_type == "prepare"
        assert events[-1].status == "active"
        assert profile.status == "active"
        assert profile.last_health_at is not None
        assert isinstance(profile.last_health_at, datetime)
        await _purge(session, user, role, account, profile)


def test_error_message_contract() -> None:
    for code in (ROLE_NOT_FOUND, PROFILE_NOT_BOUND, BITBROWSER_UNREACHABLE, PROFILE_NOT_FOUND, CDP_NOT_READY):
        assert browser_prepare.ERROR_MESSAGES[code]
