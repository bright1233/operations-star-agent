from app.tools.analysis_source import extract_analysis_items


def test_extracts_competitor_export_posts() -> None:
    payload = {"savedCompetitorAnalyses": [{"profileHandle": "@rival", "topPosts": [{"id": "p1"}]}]}
    assert extract_analysis_items("competitor", payload) == [{"id": "p1"}]


def test_extracts_main_posts_and_replies_from_shared_plugin_storage() -> None:
    payload = {
        "savedReplyAnalyses": [
            {"stats": {"analysisKind": "posts", "allReplies": [{"id": "post-1"}]}},
            {"stats": {"analysisKind": "replies", "allReplies": [{"id": "reply-1"}]}},
        ]
    }
    assert extract_analysis_items("main_post", payload) == [{"id": "post-1"}]
    assert extract_analysis_items("reply", payload) == [{"id": "reply-1"}]


def test_extracts_direct_items_for_api_envelope() -> None:
    assert extract_analysis_items("reply", {"items": [{"id": "r1"}]}) == [{"id": "r1"}]
