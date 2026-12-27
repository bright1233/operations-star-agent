"""Read structured publication state emitted by the existing reply runner."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _parse_datetime(value: Any) -> datetime:
    text = str(value or "").strip()
    if text:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime.now(UTC)


def read_reply_runtime(task_id: str, web_runtime_root: str | Path) -> dict[str, Any]:
    """Return publication IDs and progress without relying on process exit status."""
    run_dir = Path(web_runtime_root).resolve() / "tasks" / task_id
    records: list[dict[str, Any]] = []
    published_by_account: dict[str, dict[str, datetime]] = {}

    for state_dir in run_dir.glob("runtime/*/state"):
        account_name = state_dir.parent.name
        replied = _read_json(state_dir / "replied_tweets.json")
        if isinstance(replied, dict):
            updated_at = _parse_datetime(replied.get("updated_at"))
            target_ids = replied.get("tweet_ids")
            if isinstance(target_ids, list):
                account_records = published_by_account.setdefault(account_name, {})
                for target_id in target_ids:
                    target = str(target_id or "").strip()
                    if target:
                        account_records[target] = updated_at

        events_file = state_dir / "runner_events.jsonl"
        if not events_file.is_file():
            continue
        try:
            lines = events_file.read_bytes()[-512_000:].decode("utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                item = json.loads(line)
            except (ValueError, json.JSONDecodeError):
                continue
            if isinstance(item, dict) and item.get("event"):
                item["_account_name"] = account_name
                records.append(item)
                if item.get("event") in {"publish_confirmed", "replied_tweet_recorded", "publish_result"} and item.get("ok", True) is True:
                    draft = item.get("draft") if isinstance(item.get("draft"), dict) else {}
                    target = str(item.get("tweet_id") or draft.get("id") or "").strip()
                    if target:
                        published_by_account.setdefault(account_name, {})[target] = _parse_datetime(item.get("ts"))

    # Older wrappers wrote task-level events outside the per-account state directory.
    legacy_events = run_dir / task_id / "events.jsonl"
    if legacy_events.is_file():
        try:
            lines = legacy_events.read_bytes()[-512_000:].decode("utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                item = json.loads(line)
            except (ValueError, json.JSONDecodeError):
                continue
            if isinstance(item, dict) and item.get("event"):
                item["_account_name"] = ""
                records.append(item)

    records.sort(key=lambda item: str(item.get("ts", "")))
    total = next(
        (
            int(item["total"])
            for item in reversed(records)
            if item.get("event") in {"publish_attempt", "publish_result"}
            and isinstance(item.get("total"), int)
        ),
        0,
    )
    draft_count = next(
        (
            len(item["drafts"])
            for item in reversed(records)
            if item.get("event") == "drafts_saved" and isinstance(item.get("drafts"), list)
        ),
        0,
    )
    return {
        "records": records,
        "published_by_account": published_by_account,
        "published": sum(len(items) for items in published_by_account.values()),
        "total": total,
        "draft_count": draft_count,
        "updated_at": records[-1].get("ts") if records else None,
    }
