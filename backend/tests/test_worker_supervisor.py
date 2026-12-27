import asyncio

import pytest

from app.core.config import settings
from app.services import worker_supervisor as supervisor_module
from app.services.worker_supervisor import LocalWorkerSupervisor


class FakeProcess:
    _next_pid = 1000

    def __init__(self) -> None:
        self.pid = FakeProcess._next_pid
        FakeProcess._next_pid += 1
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = 0

    def kill(self) -> None:
        self.returncode = -9

    def wait(self, _timeout: int | None = None) -> int:
        return self.returncode or 0


@pytest.mark.asyncio
async def test_watchdog_restarts_a_managed_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    supervisor = LocalWorkerSupervisor()
    monkeypatch.setattr(supervisor_module, "worker_online", lambda: True)
    monkeypatch.setattr(settings, "worker_start_timeout_seconds", 1)
    monkeypatch.setattr(settings, "worker_watchdog_interval_seconds", 0.01)
    monkeypatch.setattr(supervisor, "_spawn", lambda _worker_index: FakeProcess())

    supervisor._watchdog_stop = asyncio.Event()
    await supervisor._spawn_and_wait(0)
    watchdog = asyncio.create_task(supervisor._watchdog())
    supervisor._processes[0].returncode = 1

    for _ in range(20):
        if supervisor.restart_count:
            break
        await asyncio.sleep(0.01)

    assert supervisor.restart_count == 1
    assert supervisor.managed is True
    supervisor._watchdog_stop.set()
    await watchdog
    await supervisor.stop()
