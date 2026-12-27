"""Redis-backed account locks for side-effecting tool calls."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import settings


class AccountLockError(RuntimeError):
    def __init__(self, message: str, *, code: str = "ACCOUNT_LOCK_UNAVAILABLE") -> None:
        super().__init__(message)
        self.code = code


RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

RESERVE_QUOTA_SCRIPT = """
if redis.call('exists', KEYS[1]) == 1 then
    return 1
end
local current = tonumber(redis.call('get', KEYS[2]) or '0')
local limit = tonumber(ARGV[1])
if current >= limit then
    return 0
end
redis.call('incr', KEYS[2])
redis.call('set', KEYS[1], '1', 'EX', ARGV[2])
return 1
"""


def lock_key(account_id: str) -> str:
    safe_id = re.sub(r"[^A-Za-z0-9._:-]+", "_", str(account_id).strip())
    return f"x_agent_ops:account_lock:{safe_id}"


def reserve_daily_quota(
    account_id: str,
    action: str,
    limit: int,
    request_id: str,
    *,
    ttl_seconds: int = 172800,
) -> None:
    """Atomically reserve one daily action slot for a task.

    The request marker makes retries idempotent: the same task does not consume
    another quota slot.  A quota breach raises a structured AccountLockError
    so the Worker records a permanent failure instead of retrying endlessly.
    """
    if limit <= 0:
        raise AccountLockError(f"Daily quota is disabled for {action}", code="QUOTA_EXCEEDED")
    client = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
    day = datetime.now(UTC).date().isoformat()
    safe_account = re.sub(r"[^A-Za-z0-9._:-]+", "_", str(account_id).strip())
    safe_action = re.sub(r"[^A-Za-z0-9._:-]+", "_", str(action).strip())
    safe_request = re.sub(r"[^A-Za-z0-9._:-]+", "_", str(request_id).strip())
    counter_key = f"x_agent_ops:quota:{day}:{safe_account}:{safe_action}"
    marker_key = f"x_agent_ops:quota_marker:{day}:{safe_account}:{safe_action}:{safe_request}"
    try:
        reserved = client.eval(
            RESERVE_QUOTA_SCRIPT,
            2,
            marker_key,
            counter_key,
            str(limit),
            str(max(60, ttl_seconds)),
        )
    except RedisError as exc:
        raise AccountLockError("Could not reserve daily quota", code="QUOTA_UNAVAILABLE") from exc
    if int(reserved or 0) != 1:
        raise AccountLockError(f"Daily quota exceeded for {action}", code="QUOTA_EXCEEDED")


@dataclass(frozen=True)
class RedisLockHandle:
    client: Redis
    key: str
    token: str


def try_acquire_distributed_lock(name: str, *, ttl_seconds: int = 60) -> RedisLockHandle | None:
    client = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
    safe_name = re.sub(r"[^A-Za-z0-9._:-]+", "_", str(name).strip())
    key = f"x_agent_ops:lock:{safe_name}"
    token = str(uuid4())
    try:
        acquired = client.set(key, token, nx=True, ex=max(1, ttl_seconds))
    except RedisError as exc:
        raise AccountLockError(f"Could not acquire distributed lock {safe_name}") from exc
    return RedisLockHandle(client=client, key=key, token=token) if acquired else None


def release_distributed_lock(handle: RedisLockHandle) -> None:
    try:
        handle.client.eval(RELEASE_SCRIPT, 1, handle.key, handle.token)
    except RedisError:
        return


@contextmanager
def account_locks(account_ids: list[str], request_id: str) -> Iterator[None]:
    """Acquire account locks in sorted order to prevent cross-task deadlocks."""
    normalized = sorted({str(item).strip() for item in account_ids if str(item).strip()})
    if not normalized:
        yield
        return
    token_prefix = str(request_id or uuid4())
    client: Redis | None = None
    acquired: list[tuple[str, str]] = []
    try:
        client = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
        for account_id in normalized:
            key = lock_key(account_id)
            token = f"{token_prefix}:{uuid4()}"
            try:
                ok = client.set(key, token, nx=True, ex=settings.account_lock_ttl_seconds)
            except RedisError as exc:
                raise AccountLockError(f"Could not acquire lock for {account_id}") from exc
            if not ok:
                raise AccountLockError(f"Account {account_id} is already running", code="ACCOUNT_BUSY")
            acquired.append((key, token))
        yield
    finally:
        if client is not None:
            for key, token in reversed(acquired):
                try:
                    client.eval(RELEASE_SCRIPT, 1, key, token)
                except RedisError:
                    # Expiry remains the final release mechanism if Redis is unavailable during cleanup.
                    continue
