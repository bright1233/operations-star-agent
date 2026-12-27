import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.permissions import (
    accessible_account_ids,
    ensure_account_access,
    require_roles,
)
from app.core.statuses import AccountStatus
from app.deps import current_user, db_session
from app.models import (
    AccountGroup,
    AccountGroupMember,
    AccountPolicy,
    AuditLog,
    BrowserProfile,
    User,
    XAccount,
)
from app.schemas import (
    AccountCreate,
    AccountGroupCreate,
    AccountGroupRead,
    AccountHealthRead,
    AccountImportResult,
    AccountPolicyRead,
    AccountPolicyUpdate,
    AccountRead,
    AccountStatusUpdate,
)

router = APIRouter(prefix="/accounts", tags=["accounts"])
groups_router = APIRouter(prefix="/account-groups", tags=["account-groups"])


async def write_audit(
    session: AsyncSession, user: User, action: str, resource_id: str | None = None
) -> None:
    session.add(
        AuditLog(
            actor_id=user.id,
            action=action,
            resource_type="x_account",
            resource_id=resource_id,
        )
    )


@router.get("", response_model=list[AccountRead])
async def list_accounts(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[XAccount]:
    ids = await accessible_account_ids(session, user)
    query = (
        select(XAccount).where(XAccount.id.in_(ids)).order_by(XAccount.created_at.desc())
        if ids
        else select(XAccount).where(False)
    )
    result = await session.scalars(query)
    return list(result.all())


@router.post("", response_model=AccountRead, status_code=status.HTTP_201_CREATED)
async def create_account(
    payload: AccountCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> XAccount:
    account = XAccount(
        username=payload.username,
        display_name=payload.display_name,
        provider=payload.provider,
        daily_limit=payload.daily_limit,
    )
    session.add(account)
    try:
        await session.flush()
        await write_audit(session, user, "account.created", account.id)
        await session.commit()
        await session.refresh(account)
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already exists") from exc
    return account


@router.get("/{account_id}", response_model=AccountRead)
async def get_account(
    account_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> XAccount:
    await ensure_account_access(session, user, [account_id])
    account = await session.get(XAccount, account_id)
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    return account


@router.patch("/{account_id}/status", response_model=AccountRead)
async def update_account_status(
    account_id: str,
    payload: AccountStatusUpdate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> XAccount:
    account = await session.get(XAccount, account_id)
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    account.status = payload.status
    await write_audit(session, user, f"account.{payload.status}", account.id)
    await session.commit()
    await session.refresh(account)
    return account


@router.get("/{account_id}/policy", response_model=AccountPolicyRead)
async def get_account_policy(
    account_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AccountPolicy:
    await ensure_account_access(session, user, [account_id])
    account = await session.get(XAccount, account_id)
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    policy = await session.scalar(select(AccountPolicy).where(AccountPolicy.account_id == account_id))
    if policy is None:
        policy = AccountPolicy(account_id=account_id)
        session.add(policy)
        await session.commit()
        await session.refresh(policy)
    return policy


@router.put("/{account_id}/policy", response_model=AccountPolicyRead)
async def update_account_policy(
    account_id: str,
    payload: AccountPolicyUpdate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> AccountPolicy:
    await ensure_account_access(session, user, [account_id])
    account = await session.get(XAccount, account_id)
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    if any(value < 0 for value in payload.limits.values()):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Policy limits cannot be negative")
    policy = await session.scalar(select(AccountPolicy).where(AccountPolicy.account_id == account_id))
    is_new = policy is None
    if policy is None:
        policy = AccountPolicy(account_id=account_id)
        session.add(policy)
        await session.flush()
    policy.persona = payload.persona
    policy.language = payload.language
    policy.timezone = payload.timezone
    policy.allowed_topics = payload.allowed_topics
    policy.blocked_topics = payload.blocked_topics
    policy.limits = payload.limits
    if not is_new:
        policy.version += 1
    session.add(
        AuditLog(
            actor_id=user.id,
            action="account_policy.updated",
            resource_type="account_policy",
            resource_id=policy.id,
            metadata_json={"account_id": account_id, "version": policy.version},
        )
    )
    await session.commit()
    await session.refresh(policy)
    return policy


def _read_json(path: str, fallback: dict) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return fallback


@router.post("/import-existing", response_model=AccountImportResult)
async def import_existing_accounts(
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> AccountImportResult:
    registry = _read_json(settings.existing_accounts_path, {})
    roles = _read_json(settings.existing_roles_path, {}).get("roles", [])
    role_by_profile = {
        str(item.get("bitBrowserProfileId")): item for item in roles if item.get("bitBrowserProfileId")
    }
    entries = registry.get("accounts", [])
    imported = updated = skipped = 0
    output: list[XAccount] = []
    for entry in entries:
        account_id = str(entry.get("accountId", "")).strip()
        profile_id = str(entry.get("profileId", "")).strip()
        if not account_id or not profile_id:
            skipped += 1
            continue
        role = role_by_profile.get(profile_id, {})
        username = str(role.get("xAccount", "")).strip().lstrip("@") or account_id
        display_name = str(role.get("roleName") or entry.get("windowName") or account_id)
        metadata = {
            "source_account_id": account_id,
            "profile_id": profile_id,
            "bitbrowser_api_url": registry.get("bitBrowserApiUrl", ""),
            "role_id": str(role.get("roleId", "")),
            "region": role.get("region", ""),
            "language": role.get("language", ""),
            "enabled_in_source": bool(entry.get("enabled", True)),
            "source_status_synced_at": datetime.now(UTC).isoformat(),
        }
        account = await session.scalar(select(XAccount).where(XAccount.username == username))
        if account is None:
            account = XAccount(
                username=username,
                display_name=display_name,
                provider="existing_tool",
                status=AccountStatus.ACTIVE,
                daily_limit=max(1, int(entry.get("dailyLimit", 20) or 20)),
                metadata_json=metadata,
            )
            session.add(account)
            imported += 1
        else:
            account.display_name = display_name
            account.daily_limit = max(1, int(entry.get("dailyLimit", account.daily_limit) or account.daily_limit))
            account.metadata_json = {**(account.metadata_json or {}), **metadata}
            updated += 1
        await session.flush()
        source_api_url = str(registry.get("bitBrowserApiUrl", "")).strip() or settings.bitbrowser_api_url
        profile = await session.scalar(
            select(BrowserProfile).where(
                BrowserProfile.provider == "bitbrowser", BrowserProfile.profile_id == profile_id
            )
        )
        bound_to_account = await session.scalar(
            select(BrowserProfile).where(BrowserProfile.account_id == account.id)
        )
        if profile is None:
            profile = BrowserProfile(
                provider="bitbrowser",
                name=display_name,
                profile_id=profile_id,
                api_base_url=source_api_url,
                account_id=account.id if bound_to_account is None else None,
                status="active",
                runtime_dir_ref=str(entry.get("runtimeDir", "")).strip() or None,
                created_by=user.id,
            )
            session.add(profile)
        elif profile.account_id == account.id or profile.account_id is None and bound_to_account is None:
            profile.account_id = account.id
            profile.api_base_url = profile.api_base_url or source_api_url
            profile.status = profile.status or "active"
        else:
            account.metadata_json = {
                **(account.metadata_json or {}),
                "browser_profile_conflict": {"profile_id": profile_id, "bound_account_id": profile.account_id},
            }
        output.append(account)
    await session.flush()
    await write_audit(session, user, "account.import_existing")
    await session.commit()
    for account in output:
        await session.refresh(account)
    return AccountImportResult(imported=imported, updated=updated, skipped=skipped, accounts=output)


@router.get("/{account_id}/health", response_model=AccountHealthRead)
async def account_health(
    account_id: str,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(current_user),
) -> AccountHealthRead:
    await ensure_account_access(session, user, [account_id])
    account = await session.get(XAccount, account_id)
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    metadata = account.metadata_json or {}
    api_url = str(metadata.get("bitbrowser_api_url", "")).strip()
    profile_id = str(metadata.get("profile_id", "")).strip() or None
    if not api_url:
        return AccountHealthRead(account_id=account.id, status=account.status, source=account.provider, profile_id=profile_id, message="No BitBrowser endpoint configured")
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            response = await client.post(f"{api_url.rstrip('/')}/health", content=b"")
            payload = response.json()
        reachable = bool(response.is_success and payload.get("success"))
        return AccountHealthRead(account_id=account.id, status=account.status, source=account.provider, profile_id=profile_id, bitbrowser_reachable=reachable, message="BitBrowser reachable" if reachable else "BitBrowser health check failed")
    except (httpx.HTTPError, ValueError) as exc:
        return AccountHealthRead(account_id=account.id, status=account.status, source=account.provider, profile_id=profile_id, bitbrowser_reachable=False, message=f"BitBrowser unavailable: {exc}")


async def group_read(
    session: AsyncSession, group: AccountGroup, visible_account_ids: set[str] | None = None
) -> AccountGroupRead:
    members = await session.scalars(select(AccountGroupMember.account_id).where(AccountGroupMember.group_id == group.id))
    account_ids = list(members)
    if visible_account_ids is not None:
        account_ids = [account_id for account_id in account_ids if account_id in visible_account_ids]
    return AccountGroupRead(id=group.id, name=group.name, description=group.description, account_ids=account_ids)


@groups_router.get("", response_model=list[AccountGroupRead])
async def list_groups(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[AccountGroupRead]:
    groups = list((await session.scalars(select(AccountGroup).order_by(AccountGroup.name))).all())
    visible_ids = await accessible_account_ids(session, user)
    output: list[AccountGroupRead] = []
    for group in groups:
        item = await group_read(session, group, visible_ids)
        if item.account_ids:
            output.append(item)
    return output


@groups_router.post("", response_model=AccountGroupRead, status_code=status.HTTP_201_CREATED)
async def create_group(
    payload: AccountGroupCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> AccountGroupRead:
    existing = await session.scalar(select(AccountGroup).where(AccountGroup.name == payload.name))
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Group name already exists")
    accounts = list((await session.scalars(select(XAccount).where(XAccount.id.in_(payload.account_ids)))).all()) if payload.account_ids else []
    if len(accounts) != len(set(payload.account_ids)):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unknown account in group")
    group = AccountGroup(name=payload.name, description=payload.description)
    session.add(group)
    await session.flush()
    for account in accounts:
        session.add(AccountGroupMember(group_id=group.id, account_id=account.id))
    await write_audit(session, user, "account_group.created", group.id)
    await session.commit()
    await session.refresh(group)
    return await group_read(session, group)


@groups_router.put("/{group_id}/members", response_model=AccountGroupRead)
async def replace_group_members(
    group_id: str,
    payload: AccountGroupCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> AccountGroupRead:
    group = await session.get(AccountGroup, group_id)
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
    accounts = list((await session.scalars(select(XAccount).where(XAccount.id.in_(payload.account_ids)))).all()) if payload.account_ids else []
    if len(accounts) != len(set(payload.account_ids)):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unknown account in group")
    from sqlalchemy import delete
    await session.execute(delete(AccountGroupMember).where(AccountGroupMember.group_id == group.id))
    for account in accounts:
        session.add(AccountGroupMember(group_id=group.id, account_id=account.id))
    await write_audit(session, user, "account_group.members_replaced", group.id)
    await session.commit()
    await session.refresh(group)
    return await group_read(session, group)
