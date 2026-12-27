"""Run the deterministic Supervisor regression set.

Usage:
    python scripts/run_routing_eval.py
"""

from __future__ import annotations

import json
from pathlib import Path

from app.agent.supervisor import supervisor_graph


def main() -> int:
    cases_path = Path(__file__).resolve().parents[1] / "evals" / "routing_cases.jsonl"
    cases = [json.loads(line) for line in cases_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    failures: list[dict[str, object]] = []
    for case in cases:
        result = supervisor_graph.invoke({"user_input": case["input"], "mode": "auto"})
        decision = result.get("supervisor_decision") or {}
        observed = {"route": result.get("route"), "intent": decision.get("intent")}
        expected = {
            "route": case["expected_route"],
            "intent": case["expected_intent"],
        }
        if any(observed.get(key) != value for key, value in expected.items()):
            failures.append({"input": case["input"], "expected": expected, "observed": observed})
    report = {"total": len(cases), "passed": len(cases) - len(failures), "failed": failures}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
