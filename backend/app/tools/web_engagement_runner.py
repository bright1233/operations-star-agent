"""Execute the legacy engagement runner with Web-owned state paths."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any

HELPER_EXPRESSION_PREFIX = "window.__xAutoEngagement."


def _install_resilient_cdp(namespace: dict[str, Any]) -> None:
    original = namespace.get("cdp_value")
    page_script = namespace.get("PAGE_SCRIPT")
    if not callable(original) or not isinstance(page_script, str):
        return

    def resilient_cdp_value(
        driver: Any,
        expression: str,
        await_promise: bool = False,
        timeout: int = 30000,
    ) -> Any:
        if HELPER_EXPRESSION_PREFIX not in expression:
            return original(driver, expression, await_promise, timeout)
        for attempt in range(2):
            try:
                ready = bool(
                    original(
                        driver,
                        "typeof window.__xAutoEngagement === 'object'",
                        False,
                        timeout,
                    )
                )
                if not ready:
                    original(driver, page_script, False, timeout)
                    time.sleep(0.25)
                return original(driver, expression, await_promise, timeout)
            except RuntimeError:
                if attempt == 0:
                    time.sleep(0.35)
                    continue
                return None
        return None

    namespace["cdp_value"] = resilient_cdp_value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--profile-lock-root", type=Path, required=True)
    parser.add_argument("--overrides", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    args, runner_args = parser.parse_known_args()

    runner = args.runner.resolve()
    engagement_root = runner.parent.parent
    sys.path.insert(0, str(engagement_root))
    source = runner.read_text(encoding="utf-8-sig")
    source = source.replace(
        'UNIFIED_REGISTRY_PATH = Path(os.environ.get("X_AGENT_OPS_REGISTRY_PATH", str(RUNTIME / "unified_tasks.json"))).expanduser()',
        'UNIFIED_REGISTRY_PATH = Path(os.environ["X_AGENT_OPS_REGISTRY_PATH"])',
        1,
    )
    args.runtime_root.mkdir(parents=True, exist_ok=True)
    args.profile_lock_root.mkdir(parents=True, exist_ok=True)
    args.overrides.parent.mkdir(parents=True, exist_ok=True)
    os.environ["X_AGENT_OPS_RUNTIME_ROOT"] = str(args.runtime_root.resolve())
    os.environ["X_AGENT_OPS_PROFILE_LOCK_ROOT"] = str(args.profile_lock_root.resolve())
    os.environ["X_AGENT_OPS_OVERRIDES_PATH"] = str(args.overrides.resolve())
    os.environ["X_AGENT_OPS_REGISTRY_PATH"] = str(args.registry.resolve())
    sys.argv = [str(runner), *runner_args]
    namespace = {"__name__": "web_engagement_legacy", "__file__": str(runner)}
    try:
        exec(compile(source, str(runner), "exec"), namespace)  # noqa: S102
        _install_resilient_cdp(namespace)
        legacy_main = namespace.get("main")
        return int(legacy_main() or 0) if callable(legacy_main) else 0
    except SystemExit as exc:
        return int(exc.code or 0)


if __name__ == "__main__":
    raise SystemExit(main())
