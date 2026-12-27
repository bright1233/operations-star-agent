from typing import Any


def _dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _stats_items(entry: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    stats = entry.get("stats") if isinstance(entry.get("stats"), dict) else entry
    kind = str(stats.get("analysisKind") or "replies")
    items = (
        stats.get("allReplies")
        or stats.get("sortedReplies")
        or stats.get("topReplies")
        or stats.get("allPosts")
        or stats.get("posts")
        or []
    )
    return kind, _dict_list(items)


def extract_analysis_items(kind: str, payload: Any) -> list[dict[str, Any]]:
    """Extract arrays from the extension's exported JSON envelope."""
    if isinstance(payload, list):
        return _dict_list(payload)
    if not isinstance(payload, dict):
        return []
    direct = payload.get("items")
    if isinstance(direct, list):
        return _dict_list(direct)

    if kind == "competitor":
        result: list[dict[str, Any]] = []
        for entry in _dict_list(payload.get("savedCompetitorAnalyses")):
            result.extend(_dict_list(entry.get("topPosts") or entry.get("posts")))
        return result

    result = []
    for entry in _dict_list(payload.get("savedReplyAnalyses")):
        entry_kind, items = _stats_items(entry)
        if kind == "main_post" and entry_kind == "posts" or kind == "reply" and entry_kind != "posts":
            result.extend(items)
    return result
