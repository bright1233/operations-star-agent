from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.statuses import AnalysisRunStatus
from app.models import AnalysisItem, AnalysisRelation, AnalysisRun, MetricsDaily
from app.tools.analysis_normalizer import normalize_analysis_item


@dataclass(frozen=True)
class AnalysisImportCounts:
    imported: int
    skipped: int
    item_count: int


async def import_analysis_items(
    session: AsyncSession,
    run: AnalysisRun,
    items: list[dict[str, Any]],
    raw_payload: dict[str, Any] | None = None,
) -> AnalysisImportCounts:
    """Normalize and persist one analysis batch without committing the session."""
    run.status = AnalysisRunStatus.IMPORTING
    run.started_at = datetime.now(UTC)
    imported = skipped = 0
    normalized = [normalize_analysis_item(run.kind, item, index) for index, item in enumerate(items)]
    existing_items = list(
        (
            await session.scalars(
                select(AnalysisItem).where(AnalysisItem.run_id == run.id)
            )
        ).all()
    )
    existing_keys = {item.item_key for item in existing_items}
    item_by_platform: dict[str, AnalysisItem] = {
        item.platform_id: item for item in existing_items if item.platform_id
    }
    seen_keys: set[str] = set()
    imported_keys: set[str] = set()
    new_items_by_key: dict[str, dict[str, Any]] = {}
    new_items: list[AnalysisItem] = []
    for item_data in normalized:
        if not item_data.get("account_id") and run.account_id:
            item_data["account_id"] = run.account_id
        item_key = item_data["item_key"]
        if item_key in existing_keys or item_key in seen_keys:
            skipped += 1
            continue
        seen_keys.add(item_key)
        imported_keys.add(item_key)
        new_items_by_key[item_key] = item_data
        item = AnalysisItem(run_id=run.id, **item_data)
        session.add(item)
        await session.flush()
        new_items.append(item)
        imported += 1
        if item.platform_id:
            item_by_platform[item.platform_id] = item
    await session.flush()
    for item_data in new_items_by_key.values():
        parent_id = item_data.get("parent_platform_id")
        if not parent_id or item_data["item_key"] not in imported_keys:
            continue
        item = await session.scalar(
            select(AnalysisItem).where(
                AnalysisItem.run_id == run.id,
                AnalysisItem.item_key == item_data["item_key"],
            )
        )
        parent = item_by_platform.get(parent_id)
        if item and parent:
            session.add(
                AnalysisRelation(
                    run_id=run.id,
                    item_id=item.id,
                    parent_item_id=parent.id,
                    relation_type="reply_to",
                )
            )
    run.item_count = int(
        (
            await session.scalar(
                select(func.count()).select_from(AnalysisItem).where(AnalysisItem.run_id == run.id)
            )
        )
        or 0
    )
    run.raw_payload = {**(run.raw_payload or {}), "items": raw_payload or {"count": len(items)}}
    run.status = AnalysisRunStatus.COMPLETED
    run.finished_at = datetime.now(UTC)
    await _update_daily_metrics(session, run, new_items)
    return AnalysisImportCounts(imported=imported, skipped=skipped, item_count=run.item_count)


async def _update_daily_metrics(
    session: AsyncSession,
    run: AnalysisRun,
    items: list[AnalysisItem],
) -> None:
    """Fold newly imported items into account metrics without double-counting reimports."""
    if not run.account_id or run.kind == "competitor":
        return
    daily: dict[str, dict[str, int]] = {}
    for item in items:
        if not item.metric_date:
            continue
        values = daily.setdefault(
            item.metric_date,
            {"likes": 0, "replies": 0, "reposts": 0, "views": 0, "posts": 0},
        )
        values["likes"] += item.likes
        values["replies"] += item.replies
        values["reposts"] += item.reposts
        values["views"] += item.views
        values["posts"] += 1 if run.kind == "main_post" else 0
    for metric_date, values in daily.items():
        metric = await session.scalar(
            select(MetricsDaily).where(
                MetricsDaily.account_id == run.account_id,
                MetricsDaily.metric_date == metric_date,
            )
        )
        if metric is None:
            session.add(MetricsDaily(account_id=run.account_id, metric_date=metric_date, **values))
            continue
        for key, value in values.items():
            setattr(metric, key, int(getattr(metric, key) or 0) + value)
