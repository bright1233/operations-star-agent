"""Run the existing Hermes reply publisher with task-scoped account inputs.

The upstream ``run_publish.py`` predates the multi-account service and reads a
single global drafts file plus a fixed CDP port.  This wrapper keeps that
implementation intact while generating a short-lived, account-specific copy
with the paths and CDP endpoint supplied by the service.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

POSTING_PATTERN = re.compile(
    r"POSTING COMPLETE:\s*(?P<posted>\d+)\s*/\s*(?P<total>\d+)\s+repl(?:y|ies) posted",
    re.IGNORECASE,
)
ACCOUNT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$")


def _load_json(path: Path) -> Any:
    with path.open(encoding="utf-8-sig") as handle:
        return json.load(handle)


def _literal(value: Path | str) -> str:
    """Return a valid Python literal for a Windows path."""
    return repr(str(value))


def _patch_publish_source(
    source: str,
    *,
    page_script: Path,
    drafts_file: Path,
    config_file: Path,
    cdp_port: int,
) -> str:
    replacements = {
        r"^EDGE_PORT\s*=.*$": f"EDGE_PORT = {cdp_port}",
        r"^SCRIPT_PATH\s*=.*$": f"SCRIPT_PATH = {_literal(page_script)}",
        r"^DRAFTS_PATH\s*=.*$": f"DRAFTS_PATH = {_literal(drafts_file)}",
        r"^CONFIG_PATH\s*=.*$": f"CONFIG_PATH = {_literal(config_file)}",
    }
    patched = source
    for pattern, replacement in replacements.items():
        # A callable replacement keeps Windows backslashes out of re.sub's
        # replacement-string escape handling (for example ``\\U`` in a path).
        patched, count = re.subn(
            pattern,
            lambda _match, value=replacement: value,
            patched,
            count=1,
            flags=re.MULTILINE,
        )
        if count != 1:
            raise ValueError(f"publish script is missing expected setting: {pattern}")
    return patched


def _cdp_port(runtime_dir: Path) -> int:
    candidates = [runtime_dir / "cdp.json", runtime_dir / "config.json"]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            payload = _load_json(path)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        raw_url = str(payload.get("cdpUrl", "")).strip()
        if not raw_url:
            continue
        parsed = urlparse(raw_url if "://" in raw_url else f"http://{raw_url}")
        if parsed.port and 1 <= parsed.port <= 65535:
            return parsed.port
    raise FileNotFoundError(f"No usable cdpUrl found in {runtime_dir}")


def _run_account(
    *,
    account_id: str,
    drafts: list[dict[str, Any]],
    runtime_root: Path,
    publish_source: str,
    page_script: Path,
    python_exe: str,
    temp_root: Path,
    timeout_seconds: int,
) -> dict[str, Any]:
    runtime_dir = runtime_root / account_id
    config_file = runtime_dir / "config.json"
    if not config_file.is_file():
        return {"account_id": account_id, "success": False, "error_code": "CONFIG_NOT_FOUND"}
    try:
        cdp_port = _cdp_port(runtime_dir)
    except (FileNotFoundError, OSError, ValueError) as exc:
        return {
            "account_id": account_id,
            "success": False,
            "error_code": "CDP_NOT_FOUND",
            "message": str(exc),
        }

    # The service uses stable snake_case fields; the existing publisher keeps
    # its historical camelCase draft contract.  Copy only fields that the
    # publisher needs, so task metadata and local paths never cross the boundary.
    legacy_drafts = [
        {
            "id": str(item.get("target_post_id", "")),
            "url": str(item.get("url", "")),
            "authorName": str(item.get("author_name", "")),
            "authorHandle": str(item.get("author_handle", "")).lstrip("@"),
            "english": str(item.get("english", "")),
        }
        for item in drafts
    ]
    drafts_file = temp_root / f"{account_id}.drafts.json"
    drafts_file.write_text(json.dumps(legacy_drafts, ensure_ascii=False, indent=2), encoding="utf-8")
    script_file = temp_root / f"{account_id}.publish.py"
    try:
        script_file.write_text(
            _patch_publish_source(
                publish_source,
                page_script=page_script,
                drafts_file=drafts_file,
                config_file=config_file,
                cdp_port=cdp_port,
            ),
            encoding="utf-8",
        )
    except (OSError, ValueError) as exc:
        return {
            "account_id": account_id,
            "success": False,
            "error_code": "PUBLISH_SCRIPT_INVALID",
            "message": str(exc),
        }

    try:
        completed = subprocess.run(
            [python_exe, "-u", str(script_file)],
            cwd=str(script_file.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return {"account_id": account_id, "success": False, "error_code": "TOOL_TIMEOUT", "message": str(exc)}
    except OSError as exc:
        return {"account_id": account_id, "success": False, "error_code": "TOOL_START_FAILED", "message": str(exc)}

    output = "\n".join(part for part in (completed.stdout, completed.stderr) if part)
    match = POSTING_PATTERN.search(output)
    posted = int(match.group("posted")) if match else 0
    total = int(match.group("total")) if match else len(drafts)
    success = completed.returncode == 0 and posted == total
    return {
        "account_id": account_id,
        "success": success,
        "posted": posted,
        "total": total,
        "returncode": completed.returncode,
        "stdout": completed.stdout[-4000:],
        "stderr": completed.stderr[-4000:],
        "error_code": None if success else ("PARTIAL_SUCCESS" if posted else "TOOL_EXIT_NONZERO"),
    }


def publish(
    *,
    drafts_file: Path,
    runtime_root: Path,
    publish_script: Path,
    python_exe: str = sys.executable,
    timeout_seconds: int = 120,
) -> dict[str, Any]:
    if not publish_script.is_file():
        return {"success": False, "error_code": "SOURCE_NOT_FOUND", "message": str(publish_script)}
    page_script = publish_script.with_name("x-page-automation.js")
    if not page_script.is_file():
        return {"success": False, "error_code": "SOURCE_NOT_FOUND", "message": str(page_script)}
    try:
        payload = _load_json(drafts_file)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {"success": False, "error_code": "INVALID_DRAFT_FILE", "message": str(exc)}
    if not isinstance(payload, list) or not payload:
        return {"success": False, "error_code": "INVALID_DRAFT_FILE", "message": "drafts must be a non-empty list"}

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in payload:
        if not isinstance(item, dict):
            return {"success": False, "error_code": "INVALID_DRAFT", "message": "draft entries must be objects"}
        account_id = str(item.get("account_id", "")).strip()
        if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
            return {"success": False, "error_code": "INVALID_DRAFT", "message": "account_id is invalid"}
        if not str(item.get("target_post_id", "")).strip() or not str(item.get("url", "")).strip() or not str(item.get("english", "")).strip():
            return {"success": False, "error_code": "INVALID_DRAFT", "message": "target_post_id, url and english are required"}
        grouped.setdefault(account_id, []).append(item)

    for account_id, account_drafts in grouped.items():
        keys = [(str(item["target_post_id"]), str(item["url"])) for item in account_drafts]
        if len(set(keys)) != len(keys):
            return {"success": False, "error_code": "INVALID_DRAFT", "message": f"duplicate drafts for {account_id}"}

    try:
        publish_source = publish_script.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return {"success": False, "error_code": "SOURCE_NOT_FOUND", "message": str(exc)}

    with tempfile.TemporaryDirectory(prefix="x-reply-publish-") as temp_dir:
        results = [
            _run_account(
                account_id=account_id,
                drafts=account_drafts,
                runtime_root=runtime_root,
                publish_source=publish_source,
                page_script=page_script,
                python_exe=python_exe,
                temp_root=Path(temp_dir),
                timeout_seconds=timeout_seconds,
            )
            for account_id, account_drafts in grouped.items()
        ]
    posted = sum(int(item.get("posted", 0)) for item in results)
    total = sum(int(item.get("total", 0)) for item in results)
    success = bool(results) and all(bool(item.get("success")) for item in results)
    return {
        "success": success,
        "posted": posted,
        "total": total,
        "accounts": results,
        "error_code": None if success else "PARTIAL_SUCCESS" if posted else "PUBLISH_FAILED",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Publish task-scoped Hermes reply drafts")
    parser.add_argument("--drafts-file", type=Path, required=True)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--publish-script", type=Path, required=True)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--timeout-seconds", type=int, default=120)
    args = parser.parse_args()
    result = publish(
        drafts_file=args.drafts_file,
        runtime_root=args.runtime_root,
        publish_script=args.publish_script,
        python_exe=args.python,
        timeout_seconds=args.timeout_seconds,
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
