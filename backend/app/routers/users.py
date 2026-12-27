from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import require_roles
from app.core.security import hash_password
from app.deps import current_user, db_session
from app.models import AuditLog, Role, User, UserAccountScope, UserRole, XAccount
from app.schemas import (
    RoleRead,
    UserAccountScopeRead,
    UserAccountScopeUpdate,
    UserAdminCreate,
    UserAdminRead,
    UserPasswordReset,
    UserRolesUpdate,
    UserStatusUpdate,
)

router = APIRouter(prefix="/users", tags=["users"])
ADMIN_ROLE_NAMES = frozenset({"admin", "ops_manager"})


async def user_with_roles(session: AsyncSession, user: User) -> UserAdminRead:
    roles = await session.scalars(
        select(Role.name).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == user.id)
    )
    role_names = list(roles)
    return UserAdminRead(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        status=user.status,
        created_at=user.created_at,
        roles=role_names,
        user_type="admin" if ADMIN_ROLE_NAMES.intersection(role_names) else "user",
    )


@router.get("/roles", response_model=list[RoleRead])
async def list_roles(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[Role]:
    _ = user
    result = await session.scalars(select(Role).order_by(Role.name))
    return list(result.all())


@router.get("", response_model=list[UserAdminRead])
async def list_users(
    session: AsyncSession = Depends(db_session), user: User = Depends(current_user)
) -> list[UserAdminRead]:
    _ = user
    users = list((await session.scalars(select(User).where(User.status != "disabled").order_by(User.created_at.desc()))).all())
    return [await user_with_roles(session, item) for item in users]


@router.post("", response_model=UserAdminRead, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: UserAdminCreate,
    session: AsyncSession = Depends(db_session),
    user: User = Depends(require_roles("admin", "ops_manager")),
) -> UserAdminRead:
    email = str(payload.email).lower()
    if await session.scalar(select(User).where(User.email == email)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")
    requested_roles = ["admin"] if payload.user_type == "admin" else ["operator"] if payload.user_type == "user" else payload.role_names
    roles = list((await session.scalars(select(Role).where(Role.name.in_(requested_roles)))).all())
    if len(roles) != len(set(requested_roles)):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unknown role")
    new_user = User(email=email, password_hash=hash_password(payload.password), display_name=payload.display_name)
    session.add(new_user)
    await session.flush()
    for role in roles:
        session.add(UserRole(user_id=new_user.id, role_id=role.id))
    await session.commit()
    await session.refresh(new_user)
    _ = user
    return await user_with_roles(session, new_user)


@router.patch("/{user_id}/status", response_model=UserAdminRead)
async def update_status(
    user_id: str,
    payload: UserStatusUpdate,
    session: AsyncSession = Depends(db_session),
    actor: User = Depends(require_roles("admin", "ops_manager")),
) -> UserAdminRead:
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if target.id == actor.id and payload.status == "disabled":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cannot disable the current user")
    if target.status != payload.status:
        target.token_version = int(target.token_version or 0) + 1
    target.status = payload.status
    await session.commit()
    await session.refresh(target)
    return await user_with_roles(session, target)


@router.post("/{user_id}/reset-password", response_model=UserAdminRead)
async def reset_password(
    user_id: str,
    payload: UserPasswordReset,
    session: AsyncSession = Depends(db_session),
    actor: User = Depends(require_roles("admin", "ops_manager")),
) -> UserAdminRead:
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    target.password_hash = hash_password(payload.password)
    target.token_version = int(target.token_version or 0) + 1
    session.add(
        AuditLog(
            actor_id=actor.id,
            action="user.password_reset",
            resource_type="user",
            resource_id=target.id,
        )
    )
    await session.commit()
    await session.refresh(target)
    return await user_with_roles(session, target)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: str,
    session: AsyncSession = Depends(db_session),
    actor: User = Depends(require_roles("admin", "ops_manager")),
) -> Response:
    target = await session.get(User, user_id)
    if target is None or target.status == "disabled":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if target.id == actor.id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cannot delete the current user")
    role_names = set(
        (
            await session.scalars(
                select(Role.name).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == target.id)
            )
        ).all()
    )
    if "admin" in role_names:
        active_admins = list(
            (
                await session.scalars(
                    select(User)
                    .join(UserRole, UserRole.user_id == User.id)
                    .join(Role, Role.id == UserRole.role_id)
                    .where(Role.name == "admin", User.status == "active")
                )
            ).all()
        )
        if len(active_admins) <= 1:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cannot delete the only active administrator")
    original_email = target.email
    target.token_version = int(target.token_version or 0) + 1
    target.status = "disabled"
    target.email = f"deleted-{target.id}@local.invalid"
    target.display_name = f"Deleted user {target.id[:8]}"
    session.add(
        AuditLog(
            actor_id=actor.id,
            action="user.deleted",
            resource_type="user",
            resource_id=target.id,
            metadata_json={"original_email": original_email},
        )
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{user_id}/account-scope", response_model=UserAccountScopeRead)
async def get_account_scope(
    user_id: str,
    session: AsyncSession = Depends(db_session),
    actor: User = Depends(require_roles("admin")),
) -> UserAccountScopeRead:
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    scopes = await session.scalars(
        select(UserAccountScope.account_id).where(UserAccountScope.user_id == target.id)
    )
    _ = actor
    return UserAccountScopeRead(user_id=target.id, account_ids=list(scopes.all()))


@router.put("/{user_id}/account-scope", response_model=UserAccountScopeRead)
async def update_account_scope(
    user_id: str,
    payload: UserAccountScopeUpdate,
    session: AsyncSession = Depends(db_session),
    actor: User = Depends(require_roles("admin")),
) -> UserAccountScopeRead:
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if len(set(payload.account_ids)) != len(payload.account_ids):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Duplicate account IDs are not allowed")
    account_ids = [account_id.strip() for account_id in payload.account_ids]
    accounts = list((await session.scalars(select(XAccount).where(XAccount.id.in_(account_ids)))).all()) if account_ids else []
    if len(accounts) != len(account_ids):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unknown account in scope")
    await session.execute(delete(UserAccountScope).where(UserAccountScope.user_id == target.id))
    for account_id in account_ids:
        session.add(UserAccountScope(user_id=target.id, account_id=account_id))
    session.add(
        AuditLog(
            actor_id=actor.id,
            action="user.account_scope_updated",
            resource_type="user",
            resource_id=target.id,
            metadata_json={"account_count": len(account_ids)},
        )
    )
    await session.commit()
    return UserAccountScopeRead(user_id=target.id, account_ids=account_ids)


@router.put("/{user_id}/roles", response_model=UserAdminRead)
async def update_roles(
    user_id: str,
    payload: UserRolesUpdate,
    session: AsyncSession = Depends(db_session),
    actor: User = Depends(require_roles("admin")),
) -> UserAdminRead:
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    roles = list((await session.scalars(select(Role).where(Role.name.in_(payload.role_names)))).all())
    if len(roles) != len(set(payload.role_names)):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unknown role")
    if target.id == actor.id and not any(role.name == "admin" for role in roles):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Current user must retain admin role")
    await session.execute(delete(UserRole).where(UserRole.user_id == target.id))
    for role in roles:
        session.add(UserRole(user_id=target.id, role_id=role.id))
    await session.commit()
    await session.refresh(target)
    return await user_with_roles(session, target)
