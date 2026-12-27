from app.agent.contracts import AgentResult, normalize_agent_result


def test_specialist_result_has_common_observability_envelope():
    result = normalize_agent_result(
        "data_agent",
        {"answer": "ok", "sources": ["metrics"], "warnings": ["部分日期缺失"]},
    )
    envelope = AgentResult.model_validate(result["agent_result"])
    assert envelope.agent == "data_agent"
    assert envelope.status == "partial"
    assert envelope.sources == ["metrics"]


def test_specialist_errors_are_marked_failed():
    result = normalize_agent_result("analysis_agent", {"errors": [{"code": "DB_TIMEOUT"}]})
    assert result["agent_result"]["status"] == "failed"
