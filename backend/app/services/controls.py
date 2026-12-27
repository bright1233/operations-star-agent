"""Shared runtime controls backed by Redis with safe config fallbacks."""

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import settings

EMERGENCY_STOP_KEY = "x_agent_ops:controls:emergency_stop"


def _redis() -> Redis:
    return Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)


def get_emergency_stop() -> tuple[bool, str]:
    """Read the shared switch, falling back to static settings when Redis is down."""
    try:
        value = _redis().get(EMERGENCY_STOP_KEY)
    except (RedisError, OSError):
        return settings.emergency_stop, "settings"
    if value is None:
        return settings.emergency_stop, "settings"
    return value in {b"1", b"true", b"TRUE"}, "redis"


def set_emergency_stop(enabled: bool) -> None:
    _redis().set(EMERGENCY_STOP_KEY, "1" if enabled else "0")
