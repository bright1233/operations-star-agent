"""Deterministic reply candidate and schedule rules shared by API and Worker."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CandidateSelection:
    candidates: list[dict[str, Any]]
    skipped: dict[str, int]


def normalize_account_ids(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise TypeError("account_ids must be a list of strings")
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        account_id = str(item).strip()
        if not account_id:
            raise ValueError("account_ids cannot contain empty values")
        if account_id not in seen:
            seen.add(account_id)
            result.append(account_id)
    return result


def parse_clock(value: Any, *, field_name: str) -> tuple[int, int]:
    text = str(value or "").strip()
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", text)
    if not match:
        raise ValueError(f"{field_name} must use HH:MM")
    return int(match.group(1)), int(match.group(2))


def validate_reply_schedule(
    *, window_start: Any, window_end: Any, interval_min_seconds: Any, interval_max_seconds: Any
) -> dict[str, Any]:
    parse_clock(window_start, field_name="window_start")
    parse_clock(window_end, field_name="window_end")
    try:
        interval_min = int(interval_min_seconds)
        interval_max = int(interval_max_seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError("reply intervals must be integers") from exc
    if interval_min < 1 or interval_max < interval_min or interval_max > 86400:
        raise ValueError("reply interval range is invalid")
    return {
        "window_start": str(window_start),
        "window_end": str(window_end),
        "interval_min_seconds": interval_min,
        "interval_max_seconds": interval_max,
    }


def candidate_key(candidate: dict[str, Any]) -> str:
    return str(
        candidate.get("id")
        or candidate.get("tweetId")
        or candidate.get("tweet_id")
        or candidate.get("tweetUrl")
        or candidate.get("url")
        or ""
    ).strip()


def select_reply_candidates(
    candidates: list[dict[str, Any]],
    *,
    replied_ids: set[str] | None = None,
    excluded_text_patterns: list[str] | None = None,
    limit: int = 10,
) -> CandidateSelection:
    """Remove invalid, duplicate, previously handled and excluded candidates."""
    if limit < 1:
        raise ValueError("limit must be positive")
    replied = {str(item).strip() for item in (replied_ids or set()) if str(item).strip()}
    patterns: list[re.Pattern[str]] = []
    for raw in excluded_text_patterns or []:
        try:
            patterns.append(re.compile(str(raw), re.IGNORECASE))
        except re.error as exc:
            raise ValueError(f"invalid excluded text pattern: {raw}") from exc

    skipped = {"invalid": 0, "duplicate": 0, "already_replied": 0, "excluded": 0}
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, dict):
            skipped["invalid"] += 1
            continue
        key = candidate_key(candidate)
        if not key:
            skipped["invalid"] += 1
            continue
        if key in seen:
            skipped["duplicate"] += 1
            continue
        seen.add(key)
        if key in replied:
            skipped["already_replied"] += 1
            continue
        text = str(candidate.get("text", "") or "")
        if any(pattern.search(text) for pattern in patterns):
            skipped["excluded"] += 1
            continue
        selected.append(candidate)
        if len(selected) >= limit:
            break
    return CandidateSelection(candidates=selected, skipped=skipped)


def available_daily_replies(*, daily_limit: int, completed_today: int, requested: int) -> int:
    if daily_limit < 0 or completed_today < 0 or requested < 0:
        raise ValueError("reply counts cannot be negative")
    return max(0, min(requested, daily_limit - completed_today))


def validate_reply_params(params: dict[str, Any]) -> dict[str, Any]:
    accounts = normalize_account_ids(params.get("account_ids", params.get("account_id", [])))
    schedule = validate_reply_schedule(
        window_start=params.get("window_start", "06:00"),
        window_end=params.get("window_end", "09:00"),
        interval_min_seconds=params.get("interval_min_seconds", 1800),
        interval_max_seconds=params.get("interval_max_seconds", 2700),
    )
    return {"account_ids": accounts, **schedule}
