from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.permissions import ensure_account_access
from app.core.security import hash_password
from app.core.statuses import TaskStatus
from app.db import SessionLocal, init_db
from app.models import AuditLog, ContentItem, Role, Task, User, UserAccountScope, UserRole, XAccount
from app.routers.accounts import get_account, list_accounts
from app.routers.analytics import overview
from app.routers.contents import list_contents, owned_content
from app.routers.tasks import create_task, get_task, list_tasks
from app.routers.users import update_account_scope
from app.schemas import TaskCreate, UserAccountScopeUpdate


@pytest.mark.asyncio
async def test_scoped_user_cannot_read_or_create_tasks_for_unassigned_account() -> None:
    await init_db()
    admin_email = f"scope-admin-{uuid4()}@example.com"
    operator_email = f"scope-operator-{uuid4()}@example.com"
    async with SessionLocal() as session:
        admin_role = await session.scalar(select(Role).where(Role.name == "admin"))
        operator_role = await session.scalar(select(Role).where(Role.name == "operator"))
        assert admin_role is not None and operator_role is not None
        admin = User(email=admin_email, password_hash=hash_password("admin-password"), display_name="Scope admin")
        operator = User(email=operator_email, password_hash=hash_password("operator-password"), display_name="Scope operator")
        account_a = XAccount(username=f"scope_a_{uuid4().hex[:8]}", display_name="Scoped A")
        account_b = XAccount(username=f"scope_b_{uuid4().hex[:8]}", display_name="Scoped B")
        test_account = XAccount(
            username=f"hidden_test_{uuid4().hex[:8]}",
            display_name="Hidden test account",
            is_test=True,
        )
        session.add_all([admin, operator, account_a, account_b, test_account])
        await session.flush()
        session.add_all(
            [
                UserRole(user_id=admin.id, role_id=admin_role.id),
                UserRole(user_id=operator.id, role_id=operator_role.id),
            ]
        )
        await session.flush()

        scope = await update_account_scope(
            operator.id,
            UserAccountScopeUpdate(account_ids=[account_a.id]),
            session,
            admin,
        )
        assert scope.account_ids == [account_a.id]
        visible = await list_accounts(session, operator)
        assert [account.id for account in visible] == [account_a.id]
        dashboard = await overview(session, operator)
        assert dashboard.total_accounts == 1
        assert dashboard.active_accounts == 1
        assert dashboard.managed_roles_total == 0
        assert dashboard.operational_roles == 0
        admin_visible = await list_accounts(session, admin)
        assert {account.id for account in admin_visible} == {account_a.id, account_b.id}
        admin_dashboard = await overview(session, admin)
        assert admin_dashboard.total_accounts == 2
        with pytest.raises(HTTPException) as error:
            await ensure_account_access(session, admin, [test_account.id])
        assert error.value.status_code == 404
        await ensure_account_access(session, operator, [account_a.id])
        with pytest.raises(HTTPException) as error:
            await get_account(account_b.id, session, operator)
        assert error.value.status_code == 404
        with pytest.raises(HTTPException) as error:
            await create_task(
                TaskCreate(type="x.competitor.analyze", target_accounts=[account_b.id]),
                session,
                operator,
            )
        assert error.value.status_code == 404

        audit = await session.scalar(
            select(AuditLog).where(
                AuditLog.actor_id == admin.id,
                AuditLog.action == "user.account_scope_updated",
                AuditLog.resource_id == operator.id,
            )
        )
        assert audit is not None
        await session.execute(delete(UserAccountScope).where(UserAccountScope.user_id == operator.id))
        await session.execute(delete(UserRole).where(UserRole.user_id.in_([admin.id, operator.id])))
        await session.execute(delete(AuditLog).where(AuditLog.id == audit.id))
        await session.execute(delete(User).where(User.id.in_([admin.id, operator.id])))
        await session.execute(
            delete(XAccount).where(XAccount.id.in_([account_a.id, account_b.id, test_account.id]))
        )
        await session.commit()


@pytest.mark.asyncio
async def test_scoped_lists_and_details_hide_other_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    await init_db()
    monkeypatch.setattr(settings, "shared_workspace", False)
    admin_email = f"scope-list-admin-{uuid4()}@example.com"
    operator_email = f"scope-list-operator-{uuid4()}@example.com"
    async with SessionLocal() as session:
        admin_role = await session.scalar(select(Role).where(Role.name == "admin"))
        operator_role = await session.scalar(select(Role).where(Role.name == "operator"))
        assert admin_role is not None and operator_role is not None
        admin = User(email=admin_email, password_hash="test", display_name="List admin")
        operator = User(email=operator_email, password_hash="test", display_name="List operator")
        account_a = XAccount(username=f"scope_list_a_{uuid4().hex[:8]}")
        account_b = XAccount(username=f"scope_list_b_{uuid4().hex[:8]}")
        session.add_all([admin, operator, account_a, account_b])
        await session.flush()
        session.add_all(
            [
                UserRole(user_id=admin.id, role_id=admin_role.id),
                UserRole(user_id=operator.id, role_id=operator_role.id),
                UserAccountScope(user_id=operator.id, account_id=account_a.id),
            ]
        )
        visible_task = Task(
            type="x.engagement.run",
            status=TaskStatus.PENDING,
            created_by=admin.id,
            target_accounts=[account_a.id],
            params={},
            dry_run=True,
        )
        hidden_task = Task(
            type="x.engagement.run",
            status=TaskStatus.PENDING,
            created_by=admin.id,
            target_accounts=[account_b.id],
            params={},
            dry_run=True,
        )
        visible_content = ContentItem(account_id=account_a.id, created_by=admin.id, body="visible")
        hidden_content = ContentItem(account_id=account_b.id, created_by=admin.id, body="hidden")
        session.add_all([visible_task, hidden_task, visible_content, hidden_content])
        await session.commit()

        assert [item.id for item in await list_tasks(session, operator)] == [visible_task.id]
        assert [item.id for item in await list_contents(session, operator)] == [visible_content.id]
        with pytest.raises(HTTPException) as task_error:
            await get_task(hidden_task.id, session, operator)
        assert task_error.value.status_code == 404
        with pytest.raises(HTTPException) as content_error:
            await owned_content(hidden_content.id, session, operator)
        assert content_error.value.status_code == 404

        await session.execute(delete(Task).where(Task.id.in_([visible_task.id, hidden_task.id])))
        await session.execute(delete(ContentItem).where(ContentItem.id.in_([visible_content.id, hidden_content.id])))
        await session.execute(delete(UserAccountScope).where(UserAccountScope.user_id == operator.id))
        await session.execute(delete(UserRole).where(UserRole.user_id.in_([admin.id, operator.id])))
        await session.execute(delete(User).where(User.id.in_([admin.id, operator.id])))
        await session.execute(delete(XAccount).where(XAccount.id.in_([account_a.id, account_b.id])))
        await session.commit()
