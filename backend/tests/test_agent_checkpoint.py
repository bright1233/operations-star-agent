from app.services.agent_checkpoint import build_resume_payload


def test_resume_payload_keeps_business_boundary_and_drops_unlisted_fields():
    payload = build_resume_payload(
        {
            "run_id": "run-1",
            "flow": "task",
            "current_phase": "awaiting_confirmation",
            "plan_hash": "abc",
            "token": "should-not-be-copied",
            "raw_tool_output": "large",
        }
    )
    assert payload["resume_boundary"] == "awaiting_confirmation"
    assert payload["plan_hash"] == "abc"
    assert "token" not in payload
    assert "raw_tool_output" not in payload
