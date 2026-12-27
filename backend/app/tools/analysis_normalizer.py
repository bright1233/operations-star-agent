import hashlib
from typing import Any


def _value(item: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _number(item: dict[str, Any], *keys: str) -> int:
    for key in keys:
        value = item.get(key)
        if value in (None, ""):
            continue
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            continue
    return 0


def normalize_analysis_item(kind: str, item: dict[str, Any], index: int) -> dict[str, Any]:
    platform_id = _value(item, "id", "tweetId", "tweet_id", "statusId") or None
    parent_platform_id = _value(item, "parentTweetId", "parent_tweet_id", "parentId", "parentTweet") or None
    author = _value(item, "authorHandle", "author", "authorUsername")
    published_at = _value(item, "timestamp", "createdAt", "publishedAt", "date")
    text = _value(item, "text", "fullText", "body")[:10000]
    item_key = platform_id or hashlib.sha256(f"{kind}|{author}|{published_at}|{text}".encode()).hexdigest()
    likes = _number(item, "likeCount", "likes", "like_count")
    replies = _number(item, "replyCount", "replies", "reply_count")
    reposts = _number(item, "repostCount", "reposts", "repost_count")
    views = _number(item, "viewCount", "views", "view_count")
    engagement = likes + replies + reposts
    if kind == "competitor":
        engagement = likes + replies * 5 + reposts * 4
        if views > 0:
            engagement += min(80, int(engagement / views * 1000))
    return {
        "account_id": _value(item, "account_id", "accountId", "collected_account_id", "collectedAccountId") or None,
        "kind": kind,
        "item_key": item_key,
        "platform_id": platform_id,
        "parent_platform_id": parent_platform_id,
        "author_handle": author,
        "parent_author_handle": _value(item, "parentAuthorHandle", "parent_author", "parentAuthor"),
        "text": text,
        "published_at": published_at,
        "metric_date": published_at[:10] if len(published_at) >= 10 else "",
        "likes": likes,
        "replies": replies,
        "reposts": reposts,
        "views": views,
        "engagement": engagement,
        "metadata_json": {"source_index": index, "url": _value(item, "url", "postUrl", "post_url")},
    }
