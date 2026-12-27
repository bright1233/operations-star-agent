import json
from io import BytesIO

import pytest
from fastapi import UploadFile
from sqlalchemy import delete, select

from app.core.config import settings
from app.db import SessionLocal, init_db
from app.models import (
    AnalysisItem,
    AnalysisRelation,
    AnalysisRun,
    CompetitorCollectionConfig,
    CompetitorTarget,
    ManagedRole,
    MetricsDaily,
    Role,
    User,
    UserRole,
    XAccount,
)
from app.routers.analysis_runs import (
    import_run,
    queue_browser_collection,
    summarize_run,
    update_competitor_config,
    upload_export,
)
from app.schemas import (
    AnalysisCollectRequest,
    AnalysisImportRequest,
    CompetitorCollectionConfigUpdate,
)
from app.tools.base import ToolResult
from app.worker.tasks import (
    _persist_analysis_import,
    _persist_collected_analysis,
    _persist_competitor_collection,
)


async def _ensure_admin_role(session, user: User) -> None:
    role = await session.scalar(select(Role).where(Role.name == "admin"))
    assert role is not None
    assigned = await session.scalar(
        select(UserRole).where(UserRole.user_id == user.id, UserRole.role_id == role.id)
    )
    if assigned is None:
        session.add(UserRole(user_id=user.id, role_id=role.id))
        await session.flush()


@pytest.mark.asyncio
async def test_import_deduplicates_items_and_links_reply_parent() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == "analysis-test@example.com"))
        if user is None:
            user = User(email="analysis-test@example.com", password_hash="test", display_name="Analysis test")
            session.add(user)
            await session.flush()
        await _ensure_admin_role(session, user)
        run = AnalysisRun(kind="reply", source="test", requested_by=user.id)
        session.add(run)
        await session.flush()

        payload = AnalysisImportRequest(
            items=[
                {"id": "post-1", "text": "parent", "likeCount": 5},
                {"id": "reply-1", "parentId": "post-1", "text": "reply", "likeCount": 2},
                {"id": "reply-1", "parentId": "post-1", "text": "reply", "likeCount": 2},
            ]
        )
        result = await import_run(run.id, payload, session, user)
        assert result.imported == 2
        assert result.skipped == 1
        assert result.item_count == 2

        summary = await summarize_run(run.id, session, user)
        assert summary.item_count == 2
        assert summary.relation_count == 1
        assert summary.totals["engagement"] == 7

        worker_result = await _persist_analysis_import(
            run.id,
            user.id,
            [{"id": "reply-2", "parentId": "post-1", "text": "worker reply", "likeCount": 1}],
            {"source": "worker-test"},
        )
        assert worker_result["success"] is True
        assert worker_result["item_count"] == 3

        await session.execute(delete(AnalysisRelation).where(AnalysisRelation.run_id == run.id))
        await session.execute(delete(AnalysisItem).where(AnalysisItem.run_id == run.id))
        await session.execute(delete(AnalysisRun).where(AnalysisRun.id == run.id))
        await session.commit()


@pytest.mark.asyncio
async def test_analysis_import_updates_daily_metrics_only_for_new_items() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == "analysis-test@example.com"))
        if user is None:
            user = User(email="analysis-test@example.com", password_hash="test", display_name="Analysis test")
            session.add(user)
            await session.flush()
        await _ensure_admin_role(session, user)
        account = await session.scalar(select(XAccount).where(XAccount.username == "analysis_metrics_account"))
        if account is None:
            account = XAccount(username="analysis_metrics_account", display_name="Metrics test")
            session.add(account)
            await session.flush()
        run = AnalysisRun(kind="main_post", source="test", requested_by=user.id, account_id=account.id)
        session.add(run)
        await session.flush()
        payload = AnalysisImportRequest(
            items=[
                {"id": "metrics-post-1", "text": "one", "likes": 3, "replies": 1, "timestamp": "2026-08-24"},
                {"id": "metrics-post-2", "text": "two", "likes": 4, "reposts": 2, "timestamp": "2026-08-24"},
            ]
        )
        await import_run(run.id, payload, session, user)
        imported_item = await session.scalar(
            select(AnalysisItem).where(AnalysisItem.run_id == run.id, AnalysisItem.item_key == "metrics-post-1")
        )
        assert imported_item is not None
        assert imported_item.account_id == account.id
        metric = await session.scalar(
            select(MetricsDaily).where(
                MetricsDaily.account_id == account.id,
                MetricsDaily.metric_date == "2026-08-24",
            )
        )
        assert metric is not None
        assert (metric.likes, metric.replies, metric.reposts, metric.posts) == (7, 1, 2, 2)

        await import_run(run.id, payload, session, user)
        await session.refresh(metric)
        assert (metric.likes, metric.replies, metric.reposts, metric.posts) == (7, 1, 2, 2)

        await session.execute(delete(MetricsDaily).where(MetricsDaily.account_id == account.id))
        await session.execute(delete(AnalysisItem).where(AnalysisItem.run_id == run.id))
        await session.execute(delete(AnalysisRun).where(AnalysisRun.id == run.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()


@pytest.mark.asyncio
async def test_plugin_export_file_upload_is_parsed_and_imported() -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == "analysis-test@example.com"))
        assert user is not None
        await _ensure_admin_role(session, user)
        run = AnalysisRun(kind="reply", source="extension_export", requested_by=user.id)
        session.add(run)
        await session.flush()
        export = {
            "savedReplyAnalyses": [
                {"stats": {"analysisKind": "replies", "allReplies": [{"id": "upload-reply", "text": "uploaded", "likes": 2}]}}
            ]
        }
        upload = UploadFile(file=BytesIO(json.dumps(export).encode("utf-8")), filename="export.json")
        result = await upload_export(run.id, upload, session, user)
        assert result.imported == 1
        assert result.status == "completed"
        await session.execute(delete(AnalysisItem).where(AnalysisItem.run_id == run.id))
        await session.execute(delete(AnalysisRun).where(AnalysisRun.id == run.id))
        await session.commit()


@pytest.mark.asyncio
async def test_collected_analysis_worker_imports_candidates_and_metrics(monkeypatch) -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == "analysis-test@example.com"))
        assert user is not None
        await _ensure_admin_role(session, user)
        account = XAccount(username="analysis_collect_account", display_name="Collect test")
        session.add(account)
        await session.flush()
        run = AnalysisRun(kind="reply", source="selenium_cdp", requested_by=user.id, account_id=account.id)
        session.add(run)
        await session.flush()
        await session.commit()

        monkeypatch.setattr(settings, "allow_existing_tool_execution", True)

        def fake_collect(*args, **kwargs):
            return ToolResult(
                True,
                data={
                    "collection": {
                        "accounts": [
                            {
                                "account_id": account.id,
                                "candidates": [
                                    {
                                        "id": "collect-1",
                                        "text": "collected",
                                        "authorHandle": "@author",
                                        "likeCount": 3,
                                        "replyCount": 1,
                                        "timestamp": "2026-08-27T10:00:00Z",
                                    }
                                ],
                            }
                        ]
                    }
                },
            )

        monkeypatch.setattr("app.worker.tasks.execute_registered_tool", fake_collect)
        result = await _persist_collected_analysis(run.id, user.id, {"account_ids": [account.id]})
        assert result["success"] is True
        assert result["imported"] == 1
        assert result["status"] == "completed"
        metric = await session.scalar(
            select(MetricsDaily).where(
                MetricsDaily.account_id == account.id,
                MetricsDaily.metric_date == "2026-08-27",
            )
        )
        assert metric is not None
        assert (metric.likes, metric.replies, metric.posts) == (3, 1, 0)

        await session.execute(delete(MetricsDaily).where(MetricsDaily.account_id == account.id))
        await session.execute(delete(AnalysisItem).where(AnalysisItem.run_id == run.id))
        await session.execute(delete(AnalysisRun).where(AnalysisRun.id == run.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()


@pytest.mark.asyncio
async def test_queue_browser_collection_requires_account_and_persists_queue_state(monkeypatch) -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == "analysis-test@example.com"))
        assert user is not None
        await _ensure_admin_role(session, user)
        account = await session.scalar(
            select(XAccount).where(XAccount.username == "analysis_queue_collect_account")
        )
        if account is None:
            account = XAccount(username="analysis_queue_collect_account", display_name="Queue collect")
            session.add(account)
            await session.flush()
        run = AnalysisRun(kind="reply", source="selenium_cdp", requested_by=user.id, account_id=account.id)
        session.add(run)
        await session.commit()

        class FakeRedis:
            def ping(self):
                return True

        class FakeQueued:
            id = "queue-collect-test"

        monkeypatch.setattr("app.routers.analysis_runs.Redis.from_url", lambda *args, **kwargs: FakeRedis())
        monkeypatch.setattr("app.routers.analysis_runs.collect_analysis_run.delay", lambda *args: FakeQueued())
        response = await queue_browser_collection(
            run.id,
            AnalysisCollectRequest(account_ids=[account.id], max_scrolls=2, candidate_limit=4),
            session,
            user,
        )
        assert response.status == "queued"
        await session.refresh(run)
        assert run.status == "queued"

        await session.execute(delete(AnalysisRun).where(AnalysisRun.id == run.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()


@pytest.mark.asyncio
async def test_competitor_collection_uses_bound_profile_without_updating_role_metrics(monkeypatch) -> None:
    await init_db()
    async with SessionLocal() as session:
        user = await session.scalar(select(User).where(User.email == "analysis-test@example.com"))
        assert user is not None
        await _ensure_admin_role(session, user)
        account = XAccount(username="competitor_collect_account", display_name="Competitor collector")
        session.add(account)
        await session.flush()
        role = ManagedRole(
            role_id="competitor-test-role",
            name="Competitor test role",
            profile_id="competitor-test-profile",
            account_id=account.id,
            x_account="own_account",
            sync_status="ready",
        )
        target = CompetitorTarget(handle="market_watch", display_name="Market Watch", created_by=user.id)
        session.add_all([role, target])
        await session.flush()
        await update_competitor_config(
            target.id,
            CompetitorCollectionConfigUpdate(account_id=account.id),
            session,
            user,
        )
        config = await session.scalar(
            select(CompetitorCollectionConfig).where(CompetitorCollectionConfig.competitor_id == target.id)
        )
        assert config is not None
        assert config.version == 1
        run = AnalysisRun(
            kind="competitor",
            source="web_competitor_timeline",
            status="queued",
            requested_by=user.id,
            account_id=account.id,
            competitor_handle=target.handle,
            raw_payload={"competitor_id": target.id, "config_version": config.version},
        )
        session.add(run)
        await session.commit()

        def fake_timeline(**kwargs):
            assert kwargs["profile_id"] == role.profile_id
            assert kwargs["handle"] == target.handle
            return {
                "success": True,
                "scroll_count": 2,
                "records": [
                    {
                        "tweetId": "competitor-post-1",
                        "text": "A strong competitor post",
                        "authorHandle": target.handle,
                        "publishedAt": "2026-09-03T08:00:00Z",
                        "likeCount": 10,
                        "replyCount": 2,
                        "repostCount": 3,
                        "viewCount": 1000,
                        "url": "https://x.com/market_watch/status/1",
                    }
                ],
            }

        monkeypatch.setattr("app.worker.tasks.collect_timeline", fake_timeline)
        result = await _persist_competitor_collection(run.id)
        assert result["success"] is True
        item = await session.scalar(select(AnalysisItem).where(AnalysisItem.run_id == run.id))
        assert item is not None
        assert item.engagement > item.likes + item.replies + item.reposts
        assert (item.metadata_json or {}).get("url") == "https://x.com/market_watch/status/1"
        metric = await session.scalar(select(MetricsDaily).where(MetricsDaily.account_id == account.id))
        assert metric is None

        await session.execute(delete(AnalysisItem).where(AnalysisItem.run_id == run.id))
        await session.execute(delete(AnalysisRun).where(AnalysisRun.id == run.id))
        await session.execute(delete(CompetitorCollectionConfig).where(CompetitorCollectionConfig.id == config.id))
        await session.execute(delete(CompetitorTarget).where(CompetitorTarget.id == target.id))
        await session.execute(delete(ManagedRole).where(ManagedRole.id == role.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()
