from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.deps import current_user, db_session
from app.models import Permission, Role, RolePermission, User, UserAccountScope, UserRole, XAccount

ADMIN_ROLES = frozenset({"admin", "ops_manager"})
FULL_ACCOUNT_SCOPE_ROLES = ADMIN_ROLES


def require_admin() -> Callable[..., Coroutine[Any, Any, User]]:
    return require_roles(*ADMIN_ROLES)


def require_roles(*allowed_roles: str) -> Callable[..., Coroutine[Any, Any, User]]:
    async def dependency(
        user: User = Depends(current_user), session: AsyncSession = Depends(db_session)
    ) -> User:
        role_names = await session.scalars(
            select(Role.name)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user.id)
        )
        if not set(role_names).intersection(allowed_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient role permission",
            )
        return user

    return dependency


async def user_role_names(session: AsyncSession, user: User) -> set[str]:
    roles = await session.scalars(
        select(Role.name).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == user.id)
    )
    return set(roles.all())


async def effective_permission_codes(session: AsyncSession, user_id: str) -> tuple[str, ...]:
    """Return the effective RBAC permission codes for a user.

    This helper is intentionally usable from the Worker, where there is no
    FastAPI request dependency.  Reading permissions at execution time means
    a queued task cannot keep running after its operator loses access.
    """
    result = await session.scalars(
        select(Permission.code)
        .join(RolePermission, RolePermission.permission_id == Permission.id)
        .join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == str(user_id))
        .distinct()
    )
    return tuple(sorted({str(code).strip() for code in result.all() if str(code).strip()}))


async def has_full_account_scope(session: AsyncSession, user: User) -> bool:
    if settings.shared_workspace:
        return True
    return bool(await user_role_names(session, user) & FULL_ACCOUNT_SCOPE_ROLES)


async def accessible_account_ids(session: AsyncSession, user: User) -> set[str]:
    if await has_full_account_scope(session, user):
        accounts = await session.scalars(select(XAccount.id).where(XAccount.is_test.is_(False)))
        return set(accounts.all())
    scopes = await session.scalars(
        select(UserAccountScope.account_id)
        .join(XAccount, XAccount.id == UserAccountScope.account_id)
        .where(UserAccountScope.user_id == user.id, XAccount.is_test.is_(False))
    )
    return set(scopes.all())


async def ensure_account_access(
    session: AsyncSession, user: User, account_ids: list[str] | set[str] | tuple[str, ...], *, hide: bool = True
) -> None:
    requested = {str(account_id).strip() for account_id in account_ids if str(account_id).strip()}
    if not requested:
        return
    allowed = await accessible_account_ids(session, user)
    if requested.issubset(allowed):
        return
    code = status.HTTP_404_NOT_FOUND if hide else status.HTTP_403_FORBIDDEN
    raise HTTPException(status_code=code, detail="Account not found" if hide else "Account access denied")


async def ensure_resource_access(
    session: AsyncSession,
    user: User,
    account_ids: list[str] | set[str] | tuple[str, ...] | None,
    created_by: str | None,
) -> None:
    """Enforce account scope for account-bound and unassigned resources."""
    requested = {str(account_id).strip() for account_id in (account_ids or []) if str(account_id).strip()}
    if requested:
        await ensure_account_access(session, user, requested)
        return
    if created_by == user.id or await has_full_account_scope(session, user):
        return
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found")
