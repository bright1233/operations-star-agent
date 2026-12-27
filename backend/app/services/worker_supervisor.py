"""Own the local Celery worker used by the standalone Windows deployment."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from kombu.exceptions import OperationalError
from redis.exceptions import RedisError

from app.core.config import settings
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)


def worker_online(queue: str | None = None, timeout: float = 1.0) -> bool:
    if queue:
        return worker_queue_status(timeout).get(queue, False)
    return worker_count(timeout) > 0


def worker_count(timeout: float = 1.0) -> int:
    try:
        inspector = celery_app.control.inspect(timeout=timeout)
        return len(inspector.stats() or {})
    except (OSError, OperationalError, RedisError, TimeoutError):
        return 0


def worker_queue_status(timeout: float | None = None) -> dict[str, bool]:
    """Report queue consumers separately so browser work cannot hide a gap."""
    status = {"default": False, "browser": False}
    probe_timeout = timeout if timeout is not None else settings.worker_probe_timeout_seconds
    try:
        inspector = celery_app.control.inspect(timeout=probe_timeout)
        active_queues = inspector.active_queues() or {}
        for queues in active_queues.values():
            for item in queues or []:
                queue_name = str(item.get("name") or "").strip()
                if queue_name in status:
                    status[queue_name] = True
    except (OSError, OperationalError, RedisError, TimeoutError):
        return status
    return status


class LocalWorkerSupervisor:
    def __init__(self) -> None:
        self._processes: dict[int, subprocess.Popen[bytes]] = {}
        self._log_handles: dict[int, BinaryIO] = {}
        self._watchdog_task: asyncio.Task[None] | None = None
        self._watchdog_stop: asyncio.Event | None = None
        self._restart_count = 0
        self._last_heartbeat_at: datetime | None = None
        self._last_error = ""

    def _spawn(self, worker_index: int) -> subprocess.Popen[bytes]:
        log_path = Path(settings.worker_log_path)
        if worker_index:
            log_path = log_path.with_name(f"{log_path.stem}-{worker_index}{log_path.suffix}")
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if log_path.exists() and log_path.stat().st_size >= 10 * 1024 * 1024:
                rotated = log_path.with_name(f"{log_path.name}.1")
                rotated.unlink(missing_ok=True)
                log_path.replace(rotated)
        except OSError:
            logger.warning("Could not rotate worker log %s", log_path)
        self._log_handles[worker_index] = log_path.open("ab", buffering=0)
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        command = [
            sys.executable,
            "-m",
            "celery",
            "-A",
            "app.worker.celery_app:celery_app",
            "worker",
            "--loglevel=INFO",
            "--pool=solo",
            f"--concurrency={settings.worker_concurrency}",
            "--queues=default,browser",
            f"--hostname=x-agent-worker-{worker_index}@%h",
        ]
        return subprocess.Popen(
            command,
            cwd=Path(__file__).resolve().parents[2],
            stdin=subprocess.DEVNULL,
            stdout=self._log_handles[worker_index],
            stderr=subprocess.STDOUT,
            creationflags=creation_flags,
        )

    async def start(self) -> None:
        self._watchdog_stop = asyncio.Event()
        if not settings.auto_start_worker:
            logger.info("Local Celery worker auto-start is disabled")
            return
        existing_count = await asyncio.to_thread(worker_count)
        missing = max(0, settings.worker_processes - existing_count)
        if missing == 0:
            logger.info("Using %s existing Celery worker(s)", existing_count)
            return
        for worker_index in range(missing):
            await self._spawn_and_wait(worker_index)
        self._watchdog_task = asyncio.create_task(self._watchdog(), name="celery-worker-watchdog")

    async def _spawn_and_wait(self, worker_index: int) -> bool:
        process = await asyncio.to_thread(self._spawn, worker_index)
        self._processes[worker_index] = process
        logger.info("Started local Celery worker %s with PID %s", worker_index, process.pid)

        for _ in range(settings.worker_start_timeout_seconds * 2):
            if process.poll() is not None:
                logger.error("Local Celery worker %s exited during startup with code %s", worker_index, process.returncode)
                self._last_error = f"Worker exited during startup with code {process.returncode}"
                return False
            if await asyncio.to_thread(worker_online):
                logger.info("Local Celery worker %s is ready", worker_index)
                self._last_heartbeat_at = datetime.now(UTC)
                self._last_error = ""
                return True
            await asyncio.sleep(0.5)
        logger.warning("Local Celery worker started but did not answer its readiness probe")
        self._last_error = "Worker did not answer its readiness probe"
        return False

    async def _watchdog(self) -> None:
        stop_event = self._watchdog_stop
        if stop_event is None:
            return
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=settings.worker_watchdog_interval_seconds
                )
                continue
            except TimeoutError:
                pass

            for worker_index, process in list(self._processes.items()):
                if process.poll() is None:
                    continue
                previous_code = process.returncode
                logger.error("Managed Celery worker %s exited with code %s; restarting", worker_index, previous_code)
                self._last_error = f"Worker {worker_index} exited with code {previous_code}"
                await self._close_process(worker_index)
                try:
                    await self._spawn_and_wait(worker_index)
                    self._restart_count += 1
                except (OSError, RuntimeError) as exc:
                    self._restart_count += 1
                    self._last_error = f"Worker restart failed: {exc}"
                    logger.exception("Could not restart local Celery worker %s", worker_index)
            if await asyncio.to_thread(worker_online):
                self._last_heartbeat_at = datetime.now(UTC)

    async def _close_process(self, worker_index: int) -> None:
        self._processes.pop(worker_index, None)
        log_handle = self._log_handles.pop(worker_index, None)
        if log_handle is not None:
            await asyncio.to_thread(log_handle.close)

    async def stop(self) -> None:
        stop_event = self._watchdog_stop
        task = self._watchdog_task
        self._watchdog_task = None
        if stop_event is not None:
            stop_event.set()
        if task is not None:
            try:
                if task.get_loop() is asyncio.get_running_loop():
                    await task
                elif not task.done():
                    task.cancel()
            except RuntimeError:
                if not task.done():
                    task.cancel()
        for worker_index, process in list(self._processes.items()):
            if process.poll() is None:
                process.terminate()
                try:
                    await asyncio.to_thread(process.wait, 10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    await asyncio.to_thread(process.wait)
            await self._close_process(worker_index)

    @property
    def restart_count(self) -> int:
        return self._restart_count

    @property
    def managed(self) -> bool:
        return bool(self._processes)

    @property
    def last_heartbeat_at(self) -> datetime | None:
        return self._last_heartbeat_at

    @property
    def last_error(self) -> str:
        return self._last_error


worker_supervisor = LocalWorkerSupervisor()
