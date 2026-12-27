"""Canonical operational metrics for the dashboard and readonly agents.

This module deliberately separates business metrics from collection diagnostics:
published comments are outbound task actions, while received comments are
inbound replies to owned posts measured from adjacent snapshots.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AnalysisItem, AnalysisRun, MetricsDaily, SocialActionEvent, Task

SHANGHAI = ZoneInfo("Asia/Shanghai")
METRIC_KEYS = ("views", "likes", "replies", "reposts")


def _parse_date(value: Any, fallback: str = "") -> str:
    text = str(value or "").strip()
    if not text:
        return fallback
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            return date.fromisoformat(text[:10]).isoformat()
        except ValueError:
            return fallback
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(SHANGHAI).date().isoformat()


def _collection_date(item: AnalysisItem, run_created_at: datetime | None) -> str:
    created = item.created_at or run_created_at
    return _parse_date(created)


def _item_key(item: AnalysisItem) -> str:
    return str(item.platform_id or item.item_key or item.id).strip()


def _delta(current: int, previous: int | None) -> int:
    if previous is None:
        return 0
    return max(0, int(current or 0) - int(previous or 0))


def _empty_day() -> dict[str, int | str]:
    return {
        "new_post_count": 0,
        "published_comment_count": 0,
        "received_comment_count": 0,
        "new_views": 0,
        "new_likes": 0,
        "new_reposts": 0,
        "new_engagement": 0,
        "collected_comment_records": 0,
    }


def _date_labels(start: date, end: date) -> list[str]:
    return [(start + timedelta(days=index)).isoformat() for index in range((end - start).days + 1)]


async def build_operation_metrics(
    session: AsyncSession,
    account_ids: set[str] | list[str],
    start_date: str,
    end_date: str,
) -> dict[str, Any]:
    """Build one canonical metric payload for a set of operational accounts."""
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    labels = _date_labels(start, end)
    days: dict[str, dict[str, int | str]] = {label: {"date": label, **_empty_day()} for label in labels}
    normalized_accounts = {str(value).strip() for value in account_ids if str(value).strip()}
    if not normalized_accounts:
        return _empty_payload(start_date, end_date, days)
    account_summary: dict[str, dict[str, int]] = {
        account_id: {
            "new_posts": 0,
            "published_comments": 0,
            "received_comments": 0,
            "new_views": 0,
            "new_likes": 0,
            "new_reposts": 0,
            "new_engagement": 0,
        }
        for account_id in normalized_accounts
    }

    runs = list(
        (
            await session.scalars(
                select(AnalysisRun).where(AnalysisRun.account_id.in_(normalized_accounts))
            )
        ).all()
    )
    run_accounts = {run.id: run.account_id for run in runs if run.account_id}
    run_created = {run.id: run.created_at for run in runs}
    run_ids = list(run_accounts)
    items = (
        list(
            (
                await session.scalars(
                    select(AnalysisItem)
                    .where(
                        AnalysisItem.run_id.in_(run_ids),
                        AnalysisItem.kind.in_(["main_post", "reply"]),
                    )
                    .order_by(AnalysisItem.created_at.asc())
                )
            ).all()
        )
        if run_ids
        else []
    )

    grouped: dict[tuple[str, str, str], list[AnalysisItem]] = defaultdict(list)
    raw_item_count = 0
    for item in items:
        account_id = str(item.account_id or run_accounts.get(item.run_id) or "").strip()
        if not account_id or account_id not in normalized_accounts:
            continue
        key = (account_id, item.kind, _item_key(item))
        raw_item_count += 1
        grouped[key].append(item)

    latest_by_post: dict[tuple[str, str], AnalysisItem] = {}
    post_dates: dict[tuple[str, str], str] = {}
    baseline_missing = 0
    observed_snapshot_dates: set[str] = set()
    for (account_id, kind, platform_key), records in grouped.items():
        records.sort(
            key=lambda item: item.created_at
            or run_created.get(item.run_id)
            or datetime.min.replace(tzinfo=UTC)
        )
        if kind == "main_post":
            publication_date = ""
            for record in reversed(records):
                publication_date = _parse_date(record.published_at, str(record.metric_date or ""))
                if publication_date:
                    break
            post_dates[(account_id, platform_key)] = publication_date
            if publication_date and start_date <= publication_date <= end_date:
                days[publication_date]["new_post_count"] += 1
                account_summary[account_id]["new_posts"] += 1

        previous: dict[str, int] | None = None
        latest_in_range: AnalysisItem | None = None
        for record in records:
            collection_date = _collection_date(record, run_created.get(record.run_id))
            if not collection_date:
                continue
            if collection_date > end_date:
                continue
            observed_snapshot_dates.add(collection_date)
            current = {key: int(getattr(record, key, 0) or 0) for key in METRIC_KEYS}
            if collection_date >= start_date:
                if previous is None:
                    baseline_missing += 1
                else:
                    row = days.get(collection_date)
                    if row is not None and kind == "main_post":
                        deltas = {key: _delta(current[key], previous[key]) for key in METRIC_KEYS}
                        row["new_views"] += deltas["views"]
                        row["new_likes"] += deltas["likes"]
                        row["new_reposts"] += deltas["reposts"]
                        row["received_comment_count"] += deltas["replies"]
                        row["new_engagement"] += (
                            deltas["likes"] + deltas["replies"] + deltas["reposts"]
                        )
                        account_summary[account_id]["new_views"] += deltas["views"]
                        account_summary[account_id]["new_likes"] += deltas["likes"]
                        account_summary[account_id]["new_reposts"] += deltas["reposts"]
                        account_summary[account_id]["received_comments"] += deltas["replies"]
                        account_summary[account_id]["new_engagement"] += (
                            deltas["likes"] + deltas["replies"] + deltas["reposts"]
                        )
                latest_in_range = record
            previous = current
        if latest_in_range is not None:
            latest_by_post[(account_id, platform_key)] = latest_in_range

    published_events = list(
        (
            await session.scalars(
                select(SocialActionEvent).where(
                    SocialActionEvent.account_id.in_(normalized_accounts),
                    SocialActionEvent.action_type == "comment",
                    SocialActionEvent.status == "success",
                    SocialActionEvent.metric_date >= start_date,
                    SocialActionEvent.metric_date <= end_date,
                )
            )
        ).all()
    )
    event_by_task: dict[str, int] = defaultdict(int)
    for event in published_events:
        event_by_task[event.task_id] += 1
        if event.metric_date in days:
            days[event.metric_date]["published_comment_count"] += 1
        account_summary[event.account_id]["published_comments"] += 1

    tasks = list(
        (
            await session.scalars(
                select(Task).where(Task.type == "x.reply.draft")
            )
        ).all()
    )
    execution = {"success": 0, "partial_success": 0, "failed": 0, "cancelled": 0}
    for task in tasks:
        targets = {str(value).strip() for value in task.target_accounts or []}
        if not targets.intersection(normalized_accounts):
            continue
        if bool((task.params or {}).get("exclude_from_operations_stats")):
            continue
        updated_date = _parse_date(task.updated_at)
        if not updated_date or not (start_date <= updated_date <= end_date):
            continue
        if task.status in execution:
            execution[task.status] += 1
        summary = (task.params or {}).get("execution_summary") or {}
        published = max(0, int(summary.get("published", 0) or 0))
        missing_events = max(0, published - event_by_task.get(task.id, 0))
        if missing_events:
            days[updated_date]["published_comment_count"] += missing_events
            for account_id in targets.intersection(normalized_accounts):
                account_summary[account_id]["published_comments"] += missing_events

    metrics_rows = list(
        (
            await session.scalars(
                select(MetricsDaily).where(
                    MetricsDaily.account_id.in_(normalized_accounts),
                    MetricsDaily.metric_date >= start_date,
                    MetricsDaily.metric_date <= end_date,
                )
            )
        ).all()
    )
    metric_dates = {str(row.metric_date) for row in metrics_rows}
    for account_id in normalized_accounts:
        if account_summary[account_id]["new_posts"]:
            continue
        for row in metrics_rows:
            if row.account_id != account_id:
                continue
            account_summary[account_id]["new_posts"] += int(row.posts or 0)
            account_summary[account_id]["received_comments"] += int(row.replies or 0)
            account_summary[account_id]["new_views"] += int(row.views or 0)
            account_summary[account_id]["new_likes"] += int(row.likes or 0)
            account_summary[account_id]["new_reposts"] += int(row.reposts or 0)
            account_summary[account_id]["new_engagement"] += int(row.likes or 0) + int(row.replies or 0) + int(row.reposts or 0)
        for label in labels:
            metric_rows_for_day = [row for row in metrics_rows if row.metric_date == label]
            days[label]["new_post_count"] = sum(int(row.posts or 0) for row in metric_rows_for_day)
            days[label]["received_comment_count"] = sum(int(row.replies or 0) for row in metric_rows_for_day)
            days[label]["new_views"] = sum(int(row.views or 0) for row in metric_rows_for_day)
            days[label]["new_likes"] = sum(int(row.likes or 0) for row in metric_rows_for_day)
            days[label]["new_reposts"] = sum(int(row.reposts or 0) for row in metric_rows_for_day)
            days[label]["new_engagement"] = sum(
                int(row.likes or 0) + int(row.replies or 0) + int(row.reposts or 0)
                for row in metric_rows_for_day
            )

    collected_comment_records = sum(
        1
        for (account_id, kind, _), records in grouped.items()
        if kind == "reply" and any(start_date <= _collection_date(item, run_created.get(item.run_id)) <= end_date for item in records)
    )
    for label in labels:
        days[label]["collected_comment_records"] = sum(
            1
            for (account_id, kind, _), records in grouped.items()
            if kind == "reply"
            and any(_collection_date(item, run_created.get(item.run_id)) == label for item in records)
        )
    cumulative = {
        key: 0
        for key in (
            "new_post_count",
            "new_views",
            "new_likes",
            "new_reposts",
            "new_engagement",
            "received_comment_count",
            "published_comment_count",
        )
    }
    for label in labels:
        for key, value in cumulative.items():
            cumulative[key] = value + int(days[label][key])
            days[label][f"{key}_cumulative"] = cumulative[key]

    unique_posts = len([key for key, value in post_dates.items() if start_date <= value <= end_date])
    if not unique_posts:
        unique_posts = sum(int(day["new_post_count"]) for day in days.values())
    terminal_tasks = sum(execution.values())
    return {
        "days": list(days.values()),
        "summary": {
            "new_post_count": unique_posts,
            "published_comment_count": cumulative["published_comment_count"],
            "received_comment_count": cumulative["received_comment_count"],
            "new_views": cumulative["new_views"],
            "new_likes": cumulative["new_likes"],
            "new_reposts": cumulative["new_reposts"],
            "new_engagement": cumulative["new_engagement"],
            "current_views": sum(int(item.views or 0) for item in latest_by_post.values()),
            "current_likes": sum(int(item.likes or 0) for item in latest_by_post.values()),
            "current_reposts": sum(int(item.reposts or 0) for item in latest_by_post.values()),
            "collected_comment_records": collected_comment_records,
            "task_execution": execution,
            "comment_task_success_rate": round(execution["success"] / terminal_tasks * 100, 1) if terminal_tasks else None,
        },
        "accounts": account_summary,
        "quality": {
            "metric_rows": len(metrics_rows),
            "observed_days": len(metric_dates),
            "expected_days": len(labels),
            "missing_dates": [label for label in labels if label not in metric_dates],
            "coverage_rate": round(len(metric_dates) / len(labels) * 100, 1) if labels else 0,
            "duplicate_snapshot_records": max(0, raw_item_count - len(grouped)),
            "baseline_missing": baseline_missing,
            "snapshot_dates": sorted(observed_snapshot_dates),
        },
        "scope": {"account_ids": sorted(normalized_accounts), "start_date": start_date, "end_date": end_date},
    }


def _latest_metric_rows(rows: list[MetricsDaily]) -> dict[str, int]:
    latest: dict[str, int] = {}
    by_account: dict[str, MetricsDaily] = {}
    for row in rows:
        current = by_account.get(row.account_id)
        if current is None or row.metric_date > current.metric_date:
            by_account[row.account_id] = row
    for row in by_account.values():
        for key in METRIC_KEYS:
            latest[key] = latest.get(key, 0) + int(getattr(row, key, 0) or 0)
    return latest


def _empty_payload(start_date: str, end_date: str, days: dict[str, dict[str, int | str]]) -> dict[str, Any]:
    return {
        "days": list(days.values()),
        "summary": {
            "new_post_count": 0,
            "published_comment_count": 0,
            "received_comment_count": 0,
            "new_views": 0,
            "new_likes": 0,
            "new_reposts": 0,
            "new_engagement": 0,
            "current_views": 0,
            "current_likes": 0,
            "current_reposts": 0,
            "collected_comment_records": 0,
            "task_execution": {"success": 0, "partial_success": 0, "failed": 0, "cancelled": 0},
            "comment_task_success_rate": None,
        },
        "quality": {
            "metric_rows": 0,
            "observed_days": 0,
            "expected_days": len(days),
            "missing_dates": list(days),
            "coverage_rate": 0,
            "duplicate_snapshot_records": 0,
            "baseline_missing": 0,
            "snapshot_dates": [],
        },
        "scope": {"account_ids": [], "start_date": start_date, "end_date": end_date},
    }
