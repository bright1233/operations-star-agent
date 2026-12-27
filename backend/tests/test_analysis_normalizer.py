from app.tools.analysis_normalizer import normalize_analysis_item


def test_normalizes_main_post_aliases_and_metrics() -> None:
    item = normalize_analysis_item(
        "main_post",
        {
            "tweet_id": "post-1",
            "authorUsername": "@brand",
            "fullText": "A launch post",
            "createdAt": "2026-08-24T10:00:00Z",
            "likes": "12",
            "replies": 3,
            "reposts": 2,
            "views": 180,
        },
        0,
    )
    assert item["kind"] == "main_post"
    assert item["platform_id"] == "post-1"
    assert item["author_handle"] == "@brand"
    assert item["text"] == "A launch post"
    assert item["metric_date"] == "2026-08-24"
    assert item["engagement"] == 17


def test_normalizes_account_ownership() -> None:
    item = normalize_analysis_item(
        "main_post",
        {"id": "post-1", "accountId": "acct-1", "text": "Owned post"},
        0,
    )

    assert item["account_id"] == "acct-1"


def test_normalizes_reply_parent_fields() -> None:
    item = normalize_analysis_item(
        "reply",
        {
            "id": "reply-1",
            "parentId": "post-1",
            "parentAuthor": "@brand",
            "author": "@operator",
            "text": "Useful reply",
            "like_count": 4,
            "reply_count": 1,
            "repost_count": 0,
        },
        4,
    )
    assert item["platform_id"] == "reply-1"
    assert item["parent_platform_id"] == "post-1"
    assert item["parent_author_handle"] == "@brand"
    assert item["engagement"] == 5


def test_normalizer_generates_stable_key_without_platform_id() -> None:
    payload = {"author": "@brand", "text": "same", "timestamp": "2026-08-24"}
    first = normalize_analysis_item("competitor", payload, 0)
    second = normalize_analysis_item("competitor", payload, 99)
    assert first["item_key"] == second["item_key"]
