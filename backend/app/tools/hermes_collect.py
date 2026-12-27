"""Run the existing Hermes browser scanner with account-scoped settings."""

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

ACCOUNT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$")


def _safe_output(value: str) -> str:
    """Keep scan diagnostics useful without returning temporary local paths."""
    return re.sub(r"(?im)^Saved to .*$", "Saved to [TEMP_OUTPUT]", value[-4000:])


def _load_json(path: Path) -> Any:
    with path.open(encoding="utf-8-sig") as handle:
        return json.load(handle)


def _literal(value: Path | str) -> str:
    return repr(str(value))


def _cdp_port(runtime_dir: Path) -> int:
    for path in (runtime_dir / "cdp.json", runtime_dir / "config.json"):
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


def _patch_scan_source(
    source: str,
    *,
    page_script: Path,
    output_file: Path,
    cdp_port: int,
    max_scrolls: int,
    candidate_limit: int,
) -> str:
    replacements = {
        r"^EDGE_PORT\s*=.*$": f"EDGE_PORT = {cdp_port}",
        r"^SCRIPT_PATH\s*=.*$": f"SCRIPT_PATH = {_literal(page_script)}",
        r"^out_path\s*=.*$": f"out_path = {_literal(output_file)}",
        r"maxScrolls\s*:\s*5\s*,\s*candidateLimit\s*:\s*10": f"maxScrolls: {max_scrolls}, candidateLimit: {candidate_limit}",
    }
    patched = source
    for pattern, replacement in replacements.items():
        patched, count = re.subn(
            pattern,
            lambda _match, value=replacement: value,
            patched,
            count=1,
            flags=re.MULTILINE,
        )
        if count != 1:
            raise ValueError(f"scan script is missing expected setting: {pattern}")
    # run_scan.py currently keeps this debugger address as a literal instead
    # of deriving it from EDGE_PORT.
    return patched.replace("127.0.0.1:9224", f"127.0.0.1:{cdp_port}")


def _run_account(
    *,
    account_id: str,
    runtime_root: Path,
    scan_source: str,
    page_script: Path,
    python_exe: str,
    temp_root: Path,
    max_scrolls: int,
    candidate_limit: int,
    timeout_seconds: int,
) -> dict[str, Any]:
    runtime_dir = runtime_root / account_id
    if not (runtime_dir / "config.json").is_file():
        return {"account_id": account_id, "success": False, "error_code": "CONFIG_NOT_FOUND"}
    try:
        cdp_port = _cdp_port(runtime_dir)
    except (FileNotFoundError, OSError, ValueError) as exc:
        return {"account_id": account_id, "success": False, "error_code": "CDP_NOT_FOUND", "message": str(exc)}

    output_file = temp_root / f"{account_id}.candidates.json"
    script_file = temp_root / f"{account_id}.scan.py"
    try:
        script_file.write_text(
            _patch_scan_source(
                scan_source,
                page_script=page_script,
                output_file=output_file,
                cdp_port=cdp_port,
                max_scrolls=max_scrolls,
                candidate_limit=candidate_limit,
            ),
            encoding="utf-8",
        )
    except (OSError, ValueError) as exc:
        return {"account_id": account_id, "success": False, "error_code": "SCAN_SCRIPT_INVALID", "message": str(exc)}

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

    candidates: list[dict[str, Any]] = []
    if output_file.is_file():
        try:
            payload = _load_json(output_file)
            if isinstance(payload, list):
                candidates = [item for item in payload if isinstance(item, dict)]
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return {
        "account_id": account_id,
        "success": completed.returncode == 0,
        "candidate_count": len(candidates),
        "candidates": candidates,
        "returncode": completed.returncode,
        "stdout": _safe_output(completed.stdout),
        "stderr": _safe_output(completed.stderr),
        "error_code": None if completed.returncode == 0 else "TOOL_EXIT_NONZERO",
    }


def collect(
    *,
    account_ids: list[str],
    runtime_root: Path,
    scan_script: Path,
    page_script: Path | None = None,
    python_exe: str = sys.executable,
    max_scrolls: int = 5,
    candidate_limit: int = 10,
    timeout_seconds: int = 120,
) -> dict[str, Any]:
    account_ids = [str(account_id).strip() for account_id in account_ids]
    if not account_ids or any(not ACCOUNT_ID_PATTERN.fullmatch(account_id) for account_id in account_ids):
        return {"success": False, "error_code": "INVALID_ACCOUNT_IDS"}
    if not 1 <= max_scrolls <= 20 or not 1 <= candidate_limit <= 100:
        return {"success": False, "error_code": "INVALID_LIMITS"}
    if not scan_script.is_file():
        return {"success": False, "error_code": "SOURCE_NOT_FOUND", "message": str(scan_script)}
    page_script = page_script or scan_script.with_name("x-page-automation.js")
    if not page_script.is_file():
        return {"success": False, "error_code": "SOURCE_NOT_FOUND", "message": str(page_script)}
    try:
        scan_source = scan_script.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return {"success": False, "error_code": "SOURCE_NOT_FOUND", "message": str(exc)}

    with tempfile.TemporaryDirectory(prefix="x-hermes-scan-") as temp_dir:
        results = [
            _run_account(
                account_id=account_id,
                runtime_root=runtime_root,
                scan_source=scan_source,
                page_script=page_script,
                python_exe=python_exe,
                temp_root=Path(temp_dir),
                max_scrolls=max_scrolls,
                candidate_limit=candidate_limit,
                timeout_seconds=timeout_seconds,
            )
            for account_id in account_ids
        ]
    return {
        "success": bool(results) and all(bool(item.get("success")) for item in results),
        "accounts": results,
        "candidate_count": sum(int(item.get("candidate_count", 0)) for item in results),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect X candidates through the existing Hermes scanner")
    parser.add_argument("--account", action="append", required=True)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--scan-script", type=Path, required=True)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--max-scrolls", type=int, default=5)
    parser.add_argument("--candidate-limit", type=int, default=10)
    parser.add_argument("--timeout-seconds", type=int, default=120)
    args = parser.parse_args()
    result = collect(
        account_ids=args.account,
        runtime_root=args.runtime_root,
        scan_script=args.scan_script,
        python_exe=args.python,
        max_scrolls=args.max_scrolls,
        candidate_limit=args.candidate_limit,
        timeout_seconds=args.timeout_seconds,
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
