import os
import subprocess
import sys
from pathlib import Path


def test_wrapper_prioritizes_legacy_app_package(tmp_path) -> None:
    engagement_root = tmp_path / "x-auto-engagement"
    legacy_app = engagement_root / "app"
    legacy_app.mkdir(parents=True)
    (legacy_app / "__init__.py").write_text("", encoding="utf-8")
    (legacy_app / "bitbrowser_client.py").write_text(
        'SOURCE = "legacy-engagement"\n', encoding="utf-8"
    )
    runner = legacy_app / "runner.py"
    runner.write_text(
        "from pathlib import Path\n"
        "import os\n"
        "from app.bitbrowser_client import SOURCE\n"
        "Path(os.environ['X_AGENT_OPS_RUNTIME_ROOT']).joinpath('source.txt').write_text(SOURCE, encoding='utf-8')\n",
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    wrapper = Path(__file__).parents[1] / "app" / "tools" / "web_engagement_runner.py"
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).parents[1])

    completed = subprocess.run(
        [
            sys.executable,
            str(wrapper),
            "--runner",
            str(runner),
            "--runtime-root",
            str(runtime_root),
            "--profile-lock-root",
            str(tmp_path / "profile-locks"),
            "--overrides",
            str(tmp_path / "account_overrides.json"),
            "--registry",
            str(tmp_path / "tasks.json"),
        ],
        cwd=Path(__file__).parents[1],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
        timeout=20,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert (runtime_root / "source.txt").read_text(encoding="utf-8") == "legacy-engagement"


def test_wrapper_reinjects_page_helper_after_navigation(tmp_path) -> None:
    engagement_root = tmp_path / "x-auto-engagement"
    legacy_app = engagement_root / "app"
    legacy_app.mkdir(parents=True)
    (legacy_app / "__init__.py").write_text("", encoding="utf-8")
    runner = legacy_app / "runner.py"
    runner.write_text(
        "from pathlib import Path\n"
        "import json\n"
        "import os\n"
        "PAGE_SCRIPT = 'install-helper'\n"
        "class Driver:\n"
        "    ready = False\n"
        "def cdp_value(driver, expression, await_promise=False, timeout=30000):\n"
        "    if expression.startswith('typeof window.__xAutoEngagement'):\n"
        "        return driver.ready\n"
        "    if expression == PAGE_SCRIPT:\n"
        "        driver.ready = True\n"
        "        return {'ok': True}\n"
        "    if not driver.ready:\n"
        "        raise RuntimeError(\"Cannot read properties of undefined (reading 'getLikeInfo')\")\n"
        "    return {'ok': True, 'tweetId': '1'}\n"
        "def main():\n"
        "    result = cdp_value(Driver(), 'window.__xAutoEngagement.getLikeInfo(\\\"1\\\")')\n"
        "    Path(os.environ['X_AGENT_OPS_RUNTIME_ROOT']).joinpath('result.json').write_text(json.dumps(result), encoding='utf-8')\n"
        "    return 0\n",
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    wrapper = Path(__file__).parents[1] / "app" / "tools" / "web_engagement_runner.py"

    completed = subprocess.run(
        [
            sys.executable,
            str(wrapper),
            "--runner",
            str(runner),
            "--runtime-root",
            str(runtime_root),
            "--profile-lock-root",
            str(tmp_path / "profile-locks"),
            "--overrides",
            str(tmp_path / "account_overrides.json"),
            "--registry",
            str(tmp_path / "tasks.json"),
        ],
        cwd=Path(__file__).parents[1],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert (runtime_root / "result.json").read_text(encoding="utf-8") == '{"ok": true, "tweetId": "1"}'
