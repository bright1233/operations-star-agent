"""Task-scoped subprocess entry point for Selenium/CDP X reply operations."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from app.services.browser_session import BrowserSessionError
from app.tools.x_reply_browser import _write_event, collect_candidates, create_reply_drafts, publish_replies


def run_operation(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    accounts = payload.get("browser_profiles")
    if not isinstance(accounts, list):
        accounts = []
    event_root = Path(str(payload.get("event_root") or ".")).resolve()
    _write_event(event_root, {"event": "operation_started", "operation": operation})
    if operation in {"collect", "draft"}:
        collected: list[dict[str, Any]] = []
        account_results: list[dict[str, Any]] = []
        for account in accounts:
            if not isinstance(account, dict):
                continue
            account_id = str(account.get("account_id") or "")
            try:
                _write_event(event_root, {"event": "scan_started", "account_id": account_id}, account_id=account_id)
                if operation == "collect":
                    items = collect_candidates(
                        profile_id=str(account.get("profile_id") or ""),
                        cdp_endpoint=str(account.get("cdp_endpoint") or ""),
                        account_handle=str(account.get("account_handle") or ""),
                        max_scrolls=int(payload.get("max_scrolls", 5)),
                        candidate_limit=int(payload.get("candidate_limit", 10)),
                    )
                    account_results.append({"account_id": account_id, "success": True, "candidate_count": len(items), "candidates": items})
                    _write_event(event_root, {"event": "scan_result", "account_id": account_id, "candidate_count": len(items)}, account_id=account_id)
                else:
                    _write_event(event_root, {"event": "drafts_started", "account_id": account_id}, account_id=account_id)
                    items = create_reply_drafts(
                        account=account,
                        max_scrolls=int(payload.get("max_scrolls", 5)),
                        candidate_limit=int(payload.get("candidate_limit", 10)),
                    )
                    account_results.append({"account_id": account_id, "success": True, "draft_count": len(items), "drafts": items})
                    _write_event(event_root, {"event": "drafts_saved", "account_id": account_id, "draft_count": len(items)}, account_id=account_id)
                collected.extend(items)
            except BrowserSessionError as exc:
                account_results.append({"account_id": account_id, "success": False, "error_code": exc.code, "message": str(exc)})
                _write_event(event_root, {"event": "scan_failed", "account_id": account_id, "error_code": exc.code, "message": str(exc)[:300]}, account_id=account_id)
            except (ValueError, TypeError, OSError, RuntimeError) as exc:
                account_results.append({"account_id": account_id, "success": False, "error_code": "BROWSER_OPERATION_FAILED", "message": str(exc)[:500]})
                _write_event(event_root, {"event": "scan_failed", "account_id": account_id, "error_code": "BROWSER_OPERATION_FAILED", "message": str(exc)[:300]}, account_id=account_id)
        success = bool(account_results) and all(bool(item.get("success")) for item in account_results)
        failed_account = next((item for item in account_results if not item.get("success")), {})
        if operation == "draft":
            _write_event(event_root, {"event": "drafts_saved", "drafts": collected, "total": len(collected), "draft_count": len(collected)})
            error_code = None if success else failed_account.get("error_code") or "DRAFT_FAILED"
            return {"success": success, "error_code": error_code, "message": None if success else str(failed_account.get("message") or error_code), "accounts": account_results, "drafts": collected, "draft_count": len(collected), "total": len(collected)}
        error_code = None if success else failed_account.get("error_code") or "COLLECTION_FAILED"
        return {"success": success, "error_code": error_code, "message": None if success else str(failed_account.get("message") or error_code), "accounts": account_results, "candidates": collected, "candidate_count": len(collected)}

    if operation == "publish":
        account_map = {
            str(item.get("account_id") or ""): item
            for item in accounts
            if isinstance(item, dict) and str(item.get("account_id") or "")
        }
        result = publish_replies(
            drafts=payload.get("drafts", []),
            accounts=account_map,
            cancel_file=Path(str(payload.get("cancel_file") or "")),
            event_root=event_root,
        )
        _write_event(event_root, {"event": "publish_summary", **result})
        return result
    return {"success": False, "error_code": "OPERATION_UNSUPPORTED", "message": operation}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("collect", "draft", "publish"))
    parser.add_argument("--request-file", required=True, type=Path)
    parser.add_argument("--result-file", required=True, type=Path)
    args = parser.parse_args()
    try:
        payload = json.loads(args.request_file.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("request payload must be an object")
        result = run_operation(args.operation, payload)
    except Exception as exc:
        result = {"success": False, "error_code": "BROWSER_OPERATION_FAILED", "message": str(exc)[:700]}
    args.result_file.parent.mkdir(parents=True, exist_ok=True)
    args.result_file.write_text(json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({"success": bool(result.get("success")), "error_code": result.get("error_code")}, ensure_ascii=False))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
