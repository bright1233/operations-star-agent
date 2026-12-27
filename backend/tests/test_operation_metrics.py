from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.db import SessionLocal, init_db
from app.models import (
    AnalysisItem,
    AnalysisRun,
    MetricsDaily,
    Role,
    SocialActionEvent,
    Task,
    User,
    UserRole,
    XAccount,
)
from app.services.operation_metrics import build_operation_metrics


@pytest.mark.asyncio
async def test_operation_metrics_deduplicates_posts_and_separates_comment_metrics() -> None:
    await init_db()
    async with SessionLocal() as session:
        role = await session.scalar(select(Role).where(Role.name == "admin"))
        assert role is not None
        user = User(email=f"metrics-{uuid4()}@example.com", password_hash="test", display_name="Metrics")
        account = XAccount(username=f"metrics_{uuid4().hex[:8]}", display_name="Metrics account")
        session.add_all([user, account])
        await session.flush()
        session.add(UserRole(user_id=user.id, role_id=role.id))
        run = AnalysisRun(kind="main_post", requested_by=user.id, account_id=account.id, status="completed")
        session.add(run)
        await session.flush()
        session.add_all(
            [
                AnalysisItem(
                    run_id=run.id,
                    account_id=account.id,
                    kind="main_post",
                    item_key="post-1-before",
                    platform_id="post-1",
                    published_at="2026-09-03T08:00:00Z",
                    metric_date="2026-09-03",
                    views=5,
                    replies=0,
                    created_at=datetime(2026, 9, 2, 16, tzinfo=UTC),
                ),
                AnalysisItem(
                    run_id=run.id,
                    account_id=account.id,
                    kind="main_post",
                    item_key="post-1-after",
                    platform_id="post-1",
                    published_at="2026-09-03T08:00:00Z",
                    metric_date="2026-09-03",
                    views=10,
                    replies=3,
                    created_at=datetime(2026, 9, 4, 16, tzinfo=UTC),
                ),
                AnalysisItem(
                    run_id=run.id,
                    account_id=account.id,
                    kind="reply",
                    item_key="reply-1",
                    platform_id="reply-1",
                    metric_date="2026-09-04",
                    created_at=datetime(2026, 9, 4, 16, tzinfo=UTC),
                ),
            ]
        )
        task = Task(
            type="x.reply.draft",
            status="partial_success",
            created_by=user.id,
            target_accounts=[account.id],
            params={"execution_summary": {"published": 2, "total": 3}},
            updated_at=datetime(2026, 9, 5, 16, tzinfo=UTC),
        )
        session.add(task)
        await session.flush()
        session.add(
            SocialActionEvent(
                task_id=task.id,
                account_id=account.id,
                action_type="comment",
                target_platform_id="target-1",
                metric_date="2026-09-05",
                status="success",
            )
        )
        session.add(MetricsDaily(account_id=account.id, metric_date="2026-09-03", posts=1))
        await session.commit()

        result = await build_operation_metrics(session, {account.id}, "2026-09-02", "2026-09-06")

        assert result["summary"]["new_post_count"] == 1
        assert result["summary"]["published_comment_count"] == 2
        assert result["summary"]["received_comment_count"] == 3
        assert result["summary"]["collected_comment_records"] == 1
        assert result["quality"]["duplicate_snapshot_records"] == 1
        assert result["accounts"][account.id]["new_posts"] == 1
        assert result["accounts"][account.id]["published_comments"] == 2
