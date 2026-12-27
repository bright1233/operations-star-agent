"""Run deterministic checks for explicit memory extraction and scope rules."""

import json
from pathlib import Path

from app.services.agent_memory import extract_memory_candidates


def main() -> int:
    cases_path = Path(__file__).resolve().parents[1] / "evals" / "memory_cases.jsonl"
    cases = [json.loads(line) for line in cases_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    failures: list[dict[str, object]] = []
    for case in cases:
        candidates = extract_memory_candidates(case["message"], account_ids=case.get("account_ids", []))
        matched = next(
            (
                item
                for item in candidates
                if item.memory_type == case["expected_type"]
                and case["expected_contains"] in item.content
            ),
            None,
        )
        if bool(matched) != bool(case["expected_candidate"]):
            failures.append({"name": case["name"], "reason": "candidate expectation mismatch"})
    result = {"total": len(cases), "passed": len(cases) - len(failures), "failed": failures}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
