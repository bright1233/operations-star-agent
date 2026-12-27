import json

from app.services.browser_session import BrowserSessionError
from app.tools import x_reply_runner


def test_collect_runner_surfaces_browser_retry_error(tmp_path, monkeypatch) -> None:
    def fail_collect(**_kwargs):
        raise BrowserSessionError("CDP_NOT_READY", "BitBrowser Profile 在 3 次尝试后仍未就绪。")

    monkeypatch.setattr(x_reply_runner, "collect_candidates", fail_collect)
    result = x_reply_runner.run_operation(
        "collect",
        {
            "browser_profiles": [{"account_id": "account-1", "profile_id": "profile-1"}],
            "event_root": str(tmp_path),
        },
    )

    assert result["success"] is False
    assert result["error_code"] == "CDP_NOT_READY"
    assert "3 次尝试" in result["message"]
    records = list((tmp_path / "runtime").glob("*/state/runner_events.jsonl"))
    assert records
    events = [
        json.loads(line)["event"]
        for path in records
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert "scan_failed" in events
