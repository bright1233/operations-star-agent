"""Run deterministic Harness policy regression cases."""

from __future__ import annotations

import json
from pathlib import Path

from app.agent.contracts import AgentPolicyError
from app.agent.harness import ToolCallPolicy, evaluate_tool_call


def main() -> int:
    cases_path = Path(__file__).resolve().parents[1] / "evals" / "policy_cases.jsonl"
    cases = [json.loads(line) for line in cases_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    failures: list[dict[str, object]] = []
    for case in cases:
        policy = ToolCallPolicy(
            tool_name=case["tool"],
            account_ids=("account-1",),
            dry_run=bool(case.get("dry_run", True)),
            approved=bool(case.get("approved", False)),
            external_execution_enabled=bool(case.get("external_execution_enabled", False)),
            permissions=(
                tuple(str(item) for item in case["permissions"])
                if case.get("permissions") is not None
                else None
            ),
            request_id=str(case.get("request_id") or ""),
            environment_ready=case.get("environment_ready"),
        )
        observed = "allowed"
        try:
            evaluate_tool_call(policy)
        except AgentPolicyError:
            observed = "blocked"
        if observed != case["expected"]:
            failures.append({"name": case["name"], "expected": case["expected"], "observed": observed})
    report = {"total": len(cases), "passed": len(cases) - len(failures), "failed": failures}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
