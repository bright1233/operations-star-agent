from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


def next_publish_time(now_utc: datetime, timezone_name: str, start: str, end: str) -> datetime:
    """Return the next allowed time, handling windows that run across midnight."""
    role_timezone = timezone.utc if timezone_name.upper() in {"UTC", "ETC/UTC"} else ZoneInfo(timezone_name)
    local_now = now_utc.astimezone(role_timezone)
    start_time = time.fromisoformat(start)
    end_time = time.fromisoformat(end)
    today = local_now.date()
    starts = datetime.combine(today, start_time, role_timezone)
    ends = datetime.combine(today, end_time, role_timezone)
    crosses_midnight = end_time <= start_time
    if crosses_midnight:
        ends += timedelta(days=1)
        if local_now.time() < end_time:
            starts -= timedelta(days=1)
            ends -= timedelta(days=1)
    if starts <= local_now <= ends:
        return now_utc
    if local_now < starts:
        return starts.astimezone(timezone.utc)
    return (starts + timedelta(days=1)).astimezone(timezone.utc)
