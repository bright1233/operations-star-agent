from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    for name in ("accounts", "registry", "event_root", "base_config", "runner", "python", "launcher", "account", "window_start", "window_end", "supervisor_pid_file"):
        parser.add_argument(f"--{name.replace('_', '-')}", required=True)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    launcher = Path(args.launcher).resolve()
    spec = importlib.util.spec_from_file_location("web_hermes_launcher", launcher)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load Hermes launcher: {launcher}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.TASK_REGISTRY = Path(args.registry).resolve()
    module.TASK_EVENT_ROOT = Path(args.event_root).resolve()
    module.RUNTIME_DIR = Path(args.event_root).resolve() / "runtime"
    sys.argv = [str(launcher), "--accounts", args.accounts, "--base-config", args.base_config, "--runner", args.runner, "--python", args.python, "--account", args.account, "--window-start", args.window_start, "--window-end", args.window_end, "--supervisor-pid-file", args.supervisor_pid_file]
    if args.live:
        sys.argv.append("--live")
    return int(module.main() or 0)


if __name__ == "__main__":
    raise SystemExit(main())
