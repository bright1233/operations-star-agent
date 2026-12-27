import atexit
import os
import tempfile
from pathlib import Path

_test_database = Path(tempfile.gettempdir()) / f"x-agent-ops-pytest-{os.getpid()}.db"
_test_database.unlink(missing_ok=True)
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_test_database.as_posix()}"
os.environ["LLM_API_KEY"] = ""
os.environ["GLOBAL_DRY_RUN"] = "true"
os.environ["GLOBAL_WRITE_ENABLED"] = "false"
os.environ["SHARED_WORKSPACE"] = "false"
os.environ["ALLOW_EXISTING_TOOL_EXECUTION"] = "false"


@atexit.register
def _remove_test_database() -> None:
    try:
        _test_database.unlink(missing_ok=True)
    except OSError:
        pass
